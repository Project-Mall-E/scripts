import asyncio
import json

import pytest

from get_store_url_and_tags.enrichment.ollama_client import OllamaClient
from get_store_url_and_tags.enrichment.prompt import content_hash, validate
from get_store_url_and_tags.enrichment.runner import TagTiming, enrich, site_facts, tag_one
from get_store_url_and_tags.enrichment.vocab import SiteFacts, colour_family, material_family
from get_store_url_and_tags.main import enrich_main, parse_enrich_args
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
    def list_enrichment_stores(self):
        return sorted({r["store"] for r in self.rows})

    def list_for_enrichment(self, stores):
        return iter([r for r in self.rows if r["store"] in stores])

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
    "store": "Gap",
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
        and saved["enrichment_version"] == 2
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
    client = timed_client(
        clock, [{"message": {"content": "x"}}, {"message": {"content": "y"}}], 4.0
    )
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
        if self.table == "stores":
            found = [{"name": n} for n in sorted({r["store"] for r in self.client.rows})]
        elif self.table == "products":
            found = [{"id": i, "size_ranges": []} for i in self.ids]
        elif self.table == "product_categories":
            found = [{"product_id": i, "category_url": f"http://s/c/{i}"} for i in self.ids]
        elif self.table == "product_enrichment":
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
    for store, last in (("Gap", 2499), ("Zara", 2500)):
        afters = [q.after for q in client.pages() if q.stores == [store]]
        assert len(afters) == 3 and afters[0] is None and afters[-1] == last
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
    assert len([q for q in client.queries if q.table == "products_with_tags"]) > 2


def test_store_filter_applies_to_every_page():
    client = CappedClient(50, cap=10)
    assert run_capped(client, stores=["Gap"]).tagged == 25
    assert all(q.stores == ["Gap"] for q in client.pages())


def store_rows(sizes):
    """Rows with each store's ids in one block, as a real scrape saves them."""
    rows, next_id = [], 1
    for store, size in sizes.items():
        for _ in range(size):
            rows.append(dict(ROW, id=next_id, store=store, item_name=f"Tee {next_id}x"))
            next_id += 1
    return rows


def run_stores(storage, fail_names=(), **kw):
    model, seen = _product_client(fail_names)
    return enrich(storage, model, fetch_image=lambda u: None, **kw), seen


def test_limit_is_split_evenly_between_stores():
    storage = FakeStorage(store_rows({"Aa": 100, "Bb": 100, "Cc": 100}))
    result, _ = run_stores(storage, limit=30)
    assert {n: c.tagged for n, c in result.by_store.items()} == {"Aa": 10, "Bb": 10, "Cc": 10}
    saved = sorted(r["product_id"] for r in storage.saved)
    assert saved == [*range(1, 11), *range(101, 111), *range(201, 211)]


def test_stores_take_turns_in_the_order_products_are_tagged():
    _, seen = run_stores(FakeStorage(store_rows({"Aa": 3, "Bb": 3, "Cc": 3})))
    order = [int(p.split("Tee ")[1].split("x")[0]) for p in seen]
    assert order == [1, 4, 7, 2, 5, 8, 3, 6, 9]


def test_other_stores_use_the_rest_of_the_limit():
    storage = FakeStorage(store_rows({"Aa": 2, "Bb": 100, "Cc": 100}))
    result, _ = run_stores(storage, limit=30)
    assert [c.tagged for c in result.by_store.values()] == [2, 14, 14]


def test_tagged_products_do_not_use_up_a_stores_turn():
    rows = store_rows({"Aa": 20, "Bb": 20})
    for row in rows[:10]:
        row["content_hash"] = content_hash(site_facts(row))
    result, _ = run_stores(FakeStorage(rows), limit=8)
    assert [(c.tagged, c.skipped) for c in result.by_store.values()] == [(4, 10), (4, 0)]


def test_stores_limits_the_run_to_the_named_stores():
    client = CappedClient(20)
    result = run_capped(client, stores=["Zara", "Zara", ""], limit=4)
    assert list(result.by_store) == ["Zara"]
    assert sorted(client.saved) == [2, 4, 6, 8]
    assert not [q for q in client.queries if q.table == "stores"]


def test_store_names_come_from_the_stores_table():
    client = CappedClient(10)
    assert list(run_capped(client).by_store) == ["Gap", "Zara"]
    assert [q.table for q in client.queries][0] == "stores"


def test_store_summaries_count_tagged_skipped_and_failed():
    rows = store_rows({"Aa": 3, "Bb": 2})
    rows[0]["content_hash"] = content_hash(site_facts(rows[0]))
    result, _ = run_stores(FakeStorage(rows), fail_names=("Tee 4x",))
    assert result.store_summaries() == [
        "enrich store Aa: tagged 2, skipped 1, failed 0",
        "enrich store Bb: tagged 1, skipped 0, failed 1",
    ]
    assert (result.tagged, result.skipped, result.failed) == (3, 1, 1)


def answer(content, **stats):
    return {"message": {"content": content}, **stats}


@pytest.mark.parametrize("fence", ["```json\n{}\n```", "```\n{}\n```", "{}"])
def test_answer_in_a_code_block_is_read_without_a_retry(fence):
    client, calls = make_client([answer(fence.format('{"fit": "slim"}'))])
    assert tag_one(client, site_facts(ROW), lambda u: None)["fit"] == "slim"
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (answer("", done_reason="stop"), "the model gave an empty answer"),
        (answer('{"fit": "sl', done_reason="length"), "the model's answer was cut off"),
        (answer("Sure!", done_reason="stop"), "the model's answer is not JSON"),
    ],
)
def test_bad_answer_has_a_clear_error_text(response, message):
    client, _ = make_client([response])
    with pytest.raises(ValueError, match=message):
        client.tag("p")


def test_failed_product_log_line_shows_each_attempt_with_ollama_values(caplog):
    clock = FakeClock()
    replies = [
        answer("x", done_reason="stop", eval_count=201, prompt_eval_count=881),
        answer("", done_reason="length", eval_count=5288, prompt_eval_count=879),
    ]
    enrich(
        FakeStorage([dict(ROW)]),
        timed_client(clock, replies, 3.0),
        fetch_image=lambda u: None,
        clock=clock,
    )
    assert (
        "enrich failed for product 7: the model gave an empty answer "
        "(first attempt 3.0s, done_reason=stop, eval_count=201, prompt_eval_count=881; "
        "retry attempt 3.0s, done_reason=length, eval_count=5288, prompt_eval_count=879)"
    ) in caplog.text


def limited_client(clock, durations):
    """Each call takes the next duration; one longer than its timeout times out."""
    timeouts = []

    def transport(url, payload, timeout):
        timeouts.append(timeout)
        seconds = durations.pop(0)
        clock.now += min(seconds, timeout)
        if seconds > timeout:
            raise TimeoutError("timed out")
        return answer("x")

    return OllamaClient(model="m", transport=transport), timeouts


def test_retry_gets_only_the_time_the_first_attempt_left(caplog):
    clock = FakeClock()
    client, timeouts = limited_client(clock, [7.0, 500.0])
    result = enrich(
        FakeStorage([dict(ROW)]), client, fetch_image=lambda u: None, clock=clock, max_seconds=20
    )
    assert timeouts == [20, 13.0]
    assert (result.failed, result.model_seconds) == (1, 20.0)
    assert "the model did not answer within 13 s" in caplog.text
    assert "retry attempt 13.0s)" in caplog.text


def test_first_attempt_that_times_out_is_not_retried():
    clock = FakeClock()
    client, timeouts = limited_client(clock, [500.0])
    with pytest.raises(TimeoutError, match="within 60 s"):
        tag_one(client, site_facts(ROW), lambda u: None, clock=clock)
    assert timeouts == [60]


def test_no_retry_when_the_first_attempt_used_all_the_time():
    clock = FakeClock()
    timing = TagTiming()
    client = timed_client(clock, [answer("x")], 9.0)
    with pytest.raises(ValueError, match="not JSON; no time left for a retry"):
        tag_one(client, site_facts(ROW), lambda u: None, timing, clock, max_seconds=9)
    assert timing.retried is False


def test_max_seconds_flag():
    assert parse_enrich_args([]).max_seconds == 60
    assert parse_enrich_args(["--max-seconds", "90"]).max_seconds == 90
    with pytest.raises(SystemExit):
        parse_enrich_args(["--max-seconds", "0"])


def dropped_of(raw, **kw):
    dropped = []
    validate(raw, facts(**kw), dropped)
    return dropped


def test_dropped_values_of_single_and_list_fields_are_collected():
    raw = {
        "pattern": " Paisley ",
        "fit": "slim",
        "sleeve": 3,
        "occasion": ["casual", "Gala", 7],
        "season": "summer",
    }
    assert dropped_of(raw) == [
        ("pattern", "paisley"),
        ("sleeve", "3"),
        ("occasion", "gala"),
        ("occasion", "7"),
        ("season", "summer"),
    ]


def test_null_and_empty_values_are_not_dropped_values():
    raw = {
        "category": "",
        "pattern": None,
        "fit": "  ",
        "sleeve": [],
        "neckline": {},
        "occasion": [None, "", " "],
        "season": None,
    }
    assert dropped_of(raw) == []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({"category": "Shirt"}, []),  # moved to subcategory
        ({"category": "jeans", "subcategory": "jeans"}, []),  # repeats it
        ({"category": "shirt", "subcategory": "blouse"}, [("category", "shirt")]),  # lost
        ({"category": "clothing", "subcategory": "polo"}, [("category", "clothing")]),
        ({"category": "footwear"}, [("category", "footwear")]),
    ],
)
def test_category_counts_as_dropped_only_when_it_is_lost(raw, expected):
    assert dropped_of(raw) == expected


def test_value_replaced_by_a_store_fact_counts_only_when_it_is_not_in_the_list():
    assert dropped_of({"colour_family": "red"}, colour_name="Navy") == []
    assert dropped_of({"colour_family": "teal"}, colour_name="Navy") == [("colour_family", "teal")]


def test_dropped_value_is_cut_to_60_characters():
    assert dropped_of({"fit": "a" * 60 + "tail"}) == [("fit", "a" * 60)]


def test_collector_does_not_change_the_tags():
    raw = {"category": "shirt", "fit": "boxy", "occasion": ["casual", "gala"], "season": "summer"}
    assert validate(raw, facts(), []) == validate(raw, facts())


# No store colour or gender, so an answer with no allowed value fills no field and is retried.
BARE_ROW = dict(ROW, color_name=None, tags=[])


def test_only_the_answer_that_is_used_counts_after_a_retry():
    client, _ = make_client([reply(fit="first answer"), reply(category="tops", fit="second")])
    result = enrich(FakeStorage([dict(BARE_ROW)]), client, fetch_image=lambda u: None)
    assert result.retries == 1
    assert dict(result.dropped) == {("fit", "second"): 1}


def test_failed_product_adds_no_dropped_values():
    client, _ = make_client([reply(fit="boxy"), {"message": {"content": "bad"}}])
    result = enrich(FakeStorage([dict(BARE_ROW)]), client, fetch_image=lambda u: None)
    assert result.failed == 1 and not result.dropped


def test_run_totals_top_twenty_and_verbose_line(caplog):
    replies = [
        reply(category="tops", fit="boxy", occasion=[f"word{i:02d}" for i in range(25)]),
        reply(category="tops", fit="boxy", pattern="paisley"),
        reply(category="tops", fit="slim"),
    ]
    client, _ = make_client(replies)
    rows = [dict(ROW), dict(ROW, id=8), dict(ROW, id=9)]
    with caplog.at_level("DEBUG"):
        result = enrich(FakeStorage(rows), client, fetch_image=lambda u: None)
    lines = result.dropped_summaries()
    assert lines[0].startswith("enrich dropped values: total 28 (gender 0, ")
    assert "pattern 1," in lines[0] and "fit 2," in lines[0] and "occasion 25," in lines[0]
    assert len(lines) == 21
    assert lines[1] == "enrich dropped value: fit 'boxy' x2"
    assert lines[2] == "enrich dropped value: occasion 'word00' x1"
    assert lines[0] in caplog.messages
    product = {m.split()[2]: m for m in caplog.messages if m.startswith("enrich product ")}
    assert product["8"].endswith("dropped pattern='paisley', fit='boxy'") or product["8"].endswith(
        "dropped fit='boxy', pattern='paisley'"
    )
    assert product["9"].endswith("dropped none")


def test_enrich_command_prints_the_dropped_values(monkeypatch, capsys, tmp_path):
    client, _ = make_client([reply(category="tops", fit="boxy")])
    client.is_up = lambda: True
    monkeypatch.setattr(
        "get_store_url_and_tags.enrichment.ollama_client.OllamaClient", lambda **kw: client
    )
    row = dict(ROW, item_image_links=[])
    monkeypatch.setattr(
        "get_store_url_and_tags.app._get_storage_provider", lambda: FakeStorage([row])
    )
    monkeypatch.setattr("get_store_url_and_tags.main.setup_logging", lambda **kw: None)
    code = asyncio.run(enrich_main(["--photo-cache-dir", str(tmp_path)]))
    out = capsys.readouterr().out
    assert code == 0
    assert "enrich dropped values: total 1 (" in out
    assert "enrich dropped value: fit 'boxy' x1" in out
