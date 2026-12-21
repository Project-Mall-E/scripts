import json

import pytest

from get_store_url_and_tags.enrichment.ollama_client import OllamaClient
from get_store_url_and_tags.enrichment.prompt import content_hash, validate
from get_store_url_and_tags.enrichment.runner import TagTiming, enrich, site_facts, tag_one
from get_store_url_and_tags.enrichment.vocab import SiteFacts, colour_family, material_family
from get_store_url_and_tags.main import parse_enrich_args
from get_store_url_and_tags.storage.base import StorageProvider
from get_store_url_and_tags.storage.supabase_provider import SupabaseStorageProvider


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
    def list_for_enrichment(self, stores):
        return iter(self.rows)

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


def _product_client(fail_names=()):
    """Client whose answer depends on the product name in the prompt (thread safe)."""
    import threading

    lock = threading.Lock()
    seen = []

    def transport(url, payload, timeout):
        prompt = payload["messages"][0]["content"]
        with lock:
            seen.append(prompt)
        if any(n in prompt for n in fail_names):
            return {"message": {"content": "bad"}}
        return reply(category="tops")

    return OllamaClient(model="m", transport=transport), seen


def test_four_workers_tag_every_product_once():
    rows = [dict(ROW, id=i, item_name=f"Tee number {i}") for i in range(1, 21)]
    storage = FakeStorage(rows)
    client, _ = _product_client()
    result = enrich(storage, client, fetch_image=lambda u: None, workers=4)
    assert result.tagged == 20 and result.failed == 0
    assert sorted(r["product_id"] for r in storage.saved) == list(range(1, 21))


def test_failed_product_does_not_stop_other_workers():
    rows = [dict(ROW, id=i, item_name=f"Tee number {i}x") for i in range(1, 9)]
    storage = FakeStorage(rows)
    client, _ = _product_client(fail_names=("Tee number 3x",))
    result = enrich(storage, client, fetch_image=lambda u: None, workers=4)
    assert (result.tagged, result.failed) == (7, 1)
    assert 3 not in [r["product_id"] for r in storage.saved]


def test_failed_save_counts_failed_and_others_go_on():
    class BadSave(FakeStorage):
        def save_enrichment(self, row):
            if row["product_id"] == 2:
                raise RuntimeError("db down")
            super().save_enrichment(row)

    storage = BadSave([dict(ROW, id=i, item_name=f"Tee {i}x") for i in (1, 2, 3)])
    client, _ = _product_client()
    result = enrich(storage, client, fetch_image=lambda u: None, workers=2)
    assert (result.tagged, result.failed) == (2, 1)


def test_workers_flag():
    assert parse_enrich_args([]).workers == 1
    assert parse_enrich_args(["--workers", "4"]).workers == 4
    with pytest.raises(SystemExit):
        parse_enrich_args(["--workers", "0"])


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def timed_client(clock, replies, model_seconds):
    def transport(url, payload, timeout):
        clock.now += model_seconds
        return replies.pop(0)

    return OllamaClient(model="m", transport=transport)


def test_totals_count_products_failures_retries_and_average_times():
    clock = FakeClock()

    def slow_photo(url):
        clock.now += 2.0
        return "IMG"

    rows = [dict(ROW), dict(ROW, id=8), dict(ROW, id=9)]
    replies = [
        reply(category="tops", fit="slim"),  # product 7: one call
        {"message": {"content": "bad"}},  # product 8: bad, then good on retry
        reply(category="tops", fit="slim"),
        {"message": {"content": "x"}},  # product 9: bad twice, fails
        {"message": {"content": "y"}},
    ]
    result = enrich(
        FakeStorage(rows), timed_client(clock, replies, 3.0), fetch_image=slow_photo, clock=clock
    )
    assert (result.tagged, result.failed, result.retries) == (2, 1, 2)
    assert result.photo_seconds == 6.0 and result.model_seconds == 15.0
    assert result.avg_photo_seconds == 2.0 and result.avg_model_seconds == 5.0
    assert result.elapsed_seconds == 21.0
    assert result.products_per_minute == pytest.approx(3 * 60 / 21)
    assert "products 3, failed 1, retries 2" in result.summary()


def test_tag_one_fills_timing_even_when_it_raises():
    clock = FakeClock()

    def photo(url):
        clock.now += 1.5
        return None

    timing = TagTiming()
    client = timed_client(clock, [{"message": {"content": "x"}}, {"message": {"content": "y"}}], 4.0)
    with pytest.raises(ValueError):
        tag_one(client, site_facts(ROW), photo, timing, clock)
    assert (timing.photo_seconds, timing.model_seconds, timing.retried) == (1.5, 8.0, True)


def test_debug_log_has_photo_model_and_retry_per_product(caplog):
    clock = FakeClock()
    with caplog.at_level("DEBUG"):
        enrich(
            FakeStorage([dict(ROW)]),
            timed_client(clock, [reply(category="tops", fit="slim")], 3.0),
            fetch_image=lambda u: None,
            clock=clock,
        )
    assert "photo 0.00s, model 3.00s, retry no" in caplog.text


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


class CappedQuery:
    """One PostgREST query that returns at most `cap` rows, whatever limit is asked for."""

    def __init__(self, client, table):
        self.client, self.table = client, table
        self.after, self.ids, self.stores, self.asked = None, None, None, None

    def select(self, columns):
        return self

    def order(self, column):
        return self

    def gt(self, column, value):
        self.after = value
        return self

    def limit(self, n):
        self.asked = n
        return self

    def in_(self, column, values):
        if column == "store":
            self.stores = values
        else:
            self.ids = values
        return self

    def execute(self):
        self.client.queries.append(self)
        if self.table == "product_enrichment":
            found = [
                {"product_id": i, "content_hash": self.client.hashes[i]}
                for i in self.ids
                if i in self.client.hashes
            ]
        else:
            found = sorted(
                (
                    dict(r)
                    for r in self.client.rows
                    if (self.after is None or r["id"] > self.after)
                    and (self.stores is None or r["store"] in self.stores)
                ),
                key=lambda r: r["id"],
            )[: self.asked]
        return type("Response", (), {"data": found[: self.client.cap]})()


class CappedClient:
    def __init__(self, count, tagged=0, cap=1000):
        self.rows = [
            {
                "id": i,
                "store": "Gap" if i % 2 else "Zara",
                "item_name": f"Tee number {i}",
                "tags": [{"name": "Womens"}],
            }
            for i in range(1, count + 1)
        ]
        self.hashes = {
            r["id"]: content_hash(site_facts(dict(r, tags=["Womens"]))) for r in self.rows[:tagged]
        }
        self.cap, self.queries, self.saved = cap, [], []

    def from_(self, table):
        return CappedQuery(self, table)

    def pages(self):
        return [q for q in self.queries if q.table == "products_with_tags"]


class CappedStorage(SupabaseStorageProvider):
    def __init__(self, client):
        super().__init__("http://fake", "fake")
        self._client = client

    def save_enrichment(self, row):
        self._client.saved.append(row["product_id"])


def run_capped(client, **kw):
    model, _ = _product_client()
    return enrich(CappedStorage(client), model, fetch_image=lambda u: None, **kw)


def test_enrich_reads_every_page_past_the_server_row_cap():
    client = CappedClient(2500)
    result = run_capped(client)
    assert (result.tagged, result.skipped) == (2500, 0)
    assert sorted(client.saved) == list(range(1, 2501))
    assert [q.after for q in client.pages()] == [None, 1000, 2000, 2500]
    hash_queries = [q for q in client.queries if q.table == "product_enrichment"]
    assert max(len(q.ids) for q in hash_queries) == 100


def test_pages_shorter_than_asked_do_not_end_the_read():
    client = CappedClient(70, cap=30)
    assert run_capped(client).tagged == 70


def test_limit_counts_only_products_to_tag():
    client = CappedClient(2500, tagged=1000)
    result = run_capped(client, limit=50)
    assert (result.tagged, result.skipped) == (50, 1000)
    assert sorted(client.saved) == list(range(1001, 1051))


def test_limit_counts_a_failed_product():
    client = CappedClient(10)
    model, _ = _product_client(fail_names=("Tee number 2",))
    result = enrich(CappedStorage(client), model, fetch_image=lambda u: None, limit=3)
    assert (result.tagged, result.failed) == (2, 1)


def test_force_with_limit_tags_tagged_products_and_stops_reading():
    client = CappedClient(2500, tagged=1000)
    result = run_capped(client, limit=50, force=True)
    assert (result.tagged, result.skipped) == (50, 0)
    assert sorted(client.saved) == list(range(1, 51))
    assert len(client.pages()) == 1
    assert len([q for q in client.queries if q.table == "product_enrichment"]) == 1


def test_store_filter_applies_to_every_page():
    client = CappedClient(50, cap=10)
    assert run_capped(client, stores=["Gap"]).tagged == 25
    assert all(q.stores == ["Gap"] for q in client.pages())
