import json

import pytest

from get_store_url_and_tags.enrichment.ollama_client import OllamaClient
from get_store_url_and_tags.enrichment.prompt import content_hash, validate
from get_store_url_and_tags.enrichment.runner import enrich, site_facts
from get_store_url_and_tags.enrichment.vocab import SiteFacts, colour_family, material_family
from get_store_url_and_tags.main import parse_enrich_args
from get_store_url_and_tags.storage.base import StorageProvider


def facts(**kw):
    return SiteFacts(name="Linen Shirt", **kw)


def test_validate_drops_values_outside_the_lists():
    raw = {
        "pattern": "paisley swirl",
        "fit": "Relaxed",
        "occasion": ["casual", "gala"],
        "season": "summer",
    }
    out = validate(raw, facts())
    assert out["pattern"] is None
    assert out["fit"] == "relaxed"
    assert out["occasion"] == ["casual"]
    assert out["season"] == []  # a string where a list is expected is dropped


def test_site_colour_material_gender_win_over_the_model():
    raw = {"colour_family": "red", "material": "silk", "gender": "mens"}
    out = validate(raw, facts(colour_name="Kenya Green", material="100% Linen", gender="womens"))
    assert (out["colour_family"], out["material"], out["gender"]) == ("green", "linen", "womens")


def test_site_value_with_no_matching_word_empties_the_field_not_the_models_guess():
    out = validate({"colour_family": "red"}, facts(colour_name="Zorp"))
    assert out["colour_family"] is None


def test_model_values_used_when_site_has_none():
    out = validate({"colour_family": "blue", "gender": "kids"}, facts())
    assert (out["colour_family"], out["gender"]) == ("blue", "kids")


def test_search_terms_are_kept_free_text_and_not_filters():
    out = validate({"search_terms": ["Beach Wedding", "beach wedding", 3, " "]}, facts())
    assert out["search_terms"] == ["beach wedding"]


def test_non_object_output_raises():
    with pytest.raises(ValueError):
        validate(["x"], facts())


def test_colour_and_material_maps():
    assert colour_family("Kenya Green") == "green"
    assert (
        colour_family("Navy Blazer Stripe") is None or colour_family("Navy Blazer Stripe") == "blue"
    )
    assert colour_family(None) is None
    assert material_family("98% Cotton, 2% Elastane") == "cotton"
    assert material_family("Unobtainium") == "other"


def test_content_hash_changes_with_name_description_and_images():
    base = SiteFacts(name="a", description="d", image_urls=["u1"])
    assert content_hash(base) == content_hash(
        SiteFacts(name="a", description="d", image_urls=["u1"])
    )
    for other in (
        SiteFacts(name="b", description="d", image_urls=["u1"]),
        SiteFacts(name="a", description="e", image_urls=["u1"]),
        SiteFacts(name="a", description="d", image_urls=["u2"]),
    ):
        assert content_hash(other) != content_hash(base)


class FakeStorage(StorageProvider):
    def __init__(self, rows):
        self.rows, self.saved = rows, []

    def upsert(self, item): ...
    def get_by_url(self, url): ...
    def list_for_enrichment(self, stores, limit):
        return self.rows

    def save_enrichment(self, row):
        self.saved.append(row)


def reply(**fields):
    return {"message": {"content": json.dumps(fields)}}


def make_client(replies):
    calls = []

    def transport(url, payload, timeout):
        calls.append(payload)
        return replies.pop(0)

    return OllamaClient(model="m", transport=transport), calls


ROW = {
    "id": 7,
    "item_name": "Tee",
    "description": "soft",
    "color_name": "Navy",
    "material": None,
    "item_image_links": ["http://img/1"],
    "tags": ["Womens"],
    "content_hash": None,
}


def test_enrich_tags_new_product_and_stores_model_version_and_time():
    storage = FakeStorage([dict(ROW)])
    client, calls = make_client([reply(category="tops", fit="slim", search_terms=["navy tee"])])
    result = enrich(storage, client, fetch_image=lambda u: "IMG")
    assert (result.tagged, result.skipped) == (1, 0)
    saved = storage.saved[0]
    assert (
        saved["enrichment_model"] == "m"
        and saved["enrichment_version"] == 1
        and saved["enriched_at"]
    )
    assert saved["tags"]["colour_family"] == "blue" and saved["tags"]["gender"] == "womens"
    assert saved["search_terms"] == ["navy tee"] and "search_terms" not in saved["tags"]
    assert (
        calls[0]["images"] if "images" in calls[0] else calls[0]["messages"][0]["images"] == ["IMG"]
    )
    assert calls[0]["think"] is False and calls[0]["options"]["temperature"] == 0


def test_enrich_skips_unchanged_hash_and_retags_changed():
    same = dict(ROW, content_hash=content_hash(site_facts(ROW)))
    changed = dict(ROW, id=8, content_hash="old")
    storage = FakeStorage([same, changed])
    client, _ = make_client([reply(category="tops")])
    result = enrich(storage, client, fetch_image=lambda u: None)
    assert (result.tagged, result.skipped) == (1, 1)
    assert storage.saved[0]["product_id"] == 8


def test_bad_json_retries_once_with_thinking_on():
    storage = FakeStorage([dict(ROW)])
    client, calls = make_client([{"message": {"content": "not json"}}, reply(category="tops")])
    result = enrich(storage, client, fetch_image=lambda u: None)
    assert result.tagged == 1
    assert [c["think"] for c in calls] == [False, True]


def test_failure_after_retry_counts_failed_and_batch_goes_on():
    storage = FakeStorage([dict(ROW), dict(ROW, id=9)])
    client, _ = make_client(
        [{"message": {"content": "x"}}, {"message": {"content": "y"}}, reply(category="tops")]
    )
    result = enrich(storage, client, fetch_image=lambda u: None)
    assert (result.failed, result.tagged) == (1, 1)


def test_parse_enrich_args():
    args = parse_enrich_args(["--stores", "A,B", "--limit", "5", "--model", "gemma3:4b"])
    assert (args.stores, args.limit, args.model) == ("A,B", 5, "gemma3:4b")


def test_migration_creates_table_with_rls_and_audit_columns():
    from pathlib import Path

    sql = (
        Path(__file__).resolve().parents[2]
        / "supabase/migrations/20261220100000_product_enrichment.sql"
    ).read_text()
    for needle in (
        "enrichment_model",
        "enrichment_version",
        "enriched_at",
        "content_hash",
        "enable row level security",
    ):
        assert needle in sql


def test_category_is_derived_from_a_valid_subcategory():
    assert validate({"subcategory": "jeans"}, facts())["category"] == "bottoms"
    assert validate({"category": "shirt"}, facts())["subcategory"] == "shirt"
    assert validate({"category": "shirt"}, facts())["category"] == "tops"


def _ollama_up() -> bool:
    return OllamaClient().is_up()


@pytest.mark.skipif(not _ollama_up(), reason="Ollama is not running")
def test_real_ollama_call_returns_valid_tags_for_a_saved_product():
    from get_store_url_and_tags.enrichment.runner import tag_one
    from get_store_url_and_tags.enrichment.vocab import SINGLE_FIELDS

    product = SiteFacts(
        name="Relaxed Fit Flannel Shirt",
        description="A plaid flannel button-up shirt in brushed cotton with a relaxed fit.",
        colour_name="Brown",
        gender="mens",
    )
    tags = tag_one(OllamaClient(), product, fetch_image=lambda u: None)
    assert tags["colour_family"] == "brown" and tags["gender"] == "mens"
    for name, allowed in SINGLE_FIELDS.items():
        assert tags[name] is None or tags[name] in allowed
    assert tags["pattern"] == "plaid"
