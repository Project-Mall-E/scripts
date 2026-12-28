"""Gender, kids section and size range: store facts, the second question and the tagging order."""

import pytest

from get_store_url_and_tags.enrichment.prompt import (
    build_priority_prompt,
    build_prompt,
    content_hash,
    validate,
)
from get_store_url_and_tags.enrichment.runner import TagTiming, enrich, site_facts, tag_one
from get_store_url_and_tags.enrichment.vocab import PRIORITY_FIELDS, SINGLE_FIELDS, SiteFacts
from get_store_url_and_tags.tests.test_enrichment import (
    ROW,
    CappedClient,
    CappedStorage,
    FakeClock,
    FakeStorage,
    _product_client,
    make_client,
    reply,
)

NO_GENDER = dict(ROW, tags=[])


def facts(**kw):
    return SiteFacts(**{"name": "Linen Shirt", **kw})


def test_priority_fields_come_first():
    assert tuple(SINGLE_FIELDS)[:3] == PRIORITY_FIELDS == ("gender", "kids_section", "size_range")
    prompt = build_prompt(facts())
    places = [prompt.index(f'"{name}"') for name in SINGLE_FIELDS]
    assert places == sorted(places)
    assert list(validate({}, facts()))[:3] == list(PRIORITY_FIELDS)


def test_no_store_facts_keeps_the_models_labels_from_the_lists():
    out = validate({"gender": "Kids", "kids_section": "boys"}, facts(name="Boys' Shirt"))
    assert (out["gender"], out["kids_section"], out["size_range"]) == ("kids", "boys", None)


@pytest.mark.parametrize(
    ("product", "kept"),
    [
        ({"name": "Kids Fleece Pant"}, None),
        ({"name": "Baby Tee for Kids"}, None),
        ({"category_pages": ["http://s/plp/boys/tops"]}, "boys"),
        ({"description": "Made for boys who climb."}, "boys"),
    ],
)
def test_kids_section_needs_words_that_name_it(product, kept):
    section = "baby" if "Baby" in product.get("name", "") else "boys"
    out = validate({"gender": "kids", "kids_section": section}, facts(**product))
    assert out["kids_section"] == kept


def test_a_range_in_the_name_is_a_store_fact_before_the_store_is_read_again():
    out = validate({"size_range": None}, facts(name="Swim Short (Big & Tall)", store="Nike"))
    assert out["size_range"] == "big-tall"


def test_values_outside_the_lists_are_dropped_and_counted():
    dropped = []
    out = validate({"gender": "men", "kids_section": "teen", "size_range": "xl"}, facts(), dropped)
    assert [out[n] for n in PRIORITY_FIELDS] == [None, None, None]
    assert dropped == [("gender", "men"), ("kids_section", "teen"), ("size_range", "xl")]


def test_an_adult_product_has_no_kids_section():
    assert validate({"gender": "womens", "kids_section": "girls"}, facts())["kids_section"] is None


def test_one_store_value_wins_over_the_model():
    stated = facts(
        gender="kids", genders=["kids"], kids_sections=["girls"], size_ranges=["maternity"]
    )
    out = validate({"gender": "mens", "kids_section": "boys", "size_range": "plus"}, stated)
    assert [out[n] for n in PRIORITY_FIELDS] == ["kids", "girls", "maternity"]


@pytest.mark.parametrize(
    ("name", "kept"), [("Tee", "unisex"), ("Women's Tee", "womens"), ("Men's Tee", "mens")]
)
def test_a_product_sold_to_both_is_not_narrowed_by_the_model(name, kept):
    stated = facts(name=name, genders=["mens", "womens"])
    assert validate({"gender": "kids"}, stated)["gender"] == kept


@pytest.mark.parametrize(
    ("genders", "model", "kept"),
    [
        (["kids", "womens"], "kids", "kids"),
        (["kids", "womens"], "mens", None),
        (["kids", "mens", "womens"], "kids", "kids"),
    ],
)
def test_other_store_genders_limit_the_model(genders, model, kept):
    assert validate({"gender": model}, facts(genders=genders))["gender"] == kept


@pytest.mark.parametrize(
    ("name", "kept"), [("Linen Shirt", None), ("Unisex Linen Shirt", "unisex")]
)
def test_unisex_from_the_model_needs_words(name, kept):
    assert validate({"gender": "unisex"}, facts(name=name))["gender"] == kept


@pytest.mark.parametrize(("model", "kept"), [("petite", "petite"), ("tall", None)])
def test_two_store_size_ranges_limit_the_model(model, kept):
    stated = facts(size_ranges=["plus", "petite"])
    assert validate({"size_range": model}, stated)["size_range"] == kept


@pytest.mark.parametrize(
    ("product", "model", "kept"),
    [
        ({"description": "Also made in plus sizes."}, "plus", "plus"),
        ({"description": "Our petite fit, cut shorter."}, "petite", "petite"),
        ({"name": "Tall Rib Legging"}, "tall", "tall"),
        ({"category_pages": ["http://s/c/maternity-tops"]}, "maternity", "maternity"),
        ({"description": "Model is 5'9 tall and wears a 2X."}, "tall", None),
        ({"description": "A petite floral print."}, "petite", None),
        ({"description": "Plus, it has pockets."}, "plus", None),
        ({}, "standard", None),
    ],
)
def test_size_range_comes_only_from_the_text(product, model, kept):
    assert validate({"size_range": model}, facts(**product))["size_range"] == kept


def test_prompts_forbid_judging_a_body_and_ask_for_text_only_size_ranges():
    for prompt in (build_prompt(facts()), build_priority_prompt(facts(), ["gender"])):
        assert "Never judge the body of a person in the photo" in prompt
        assert "size_range comes only from the text" in prompt


def test_prompt_shows_the_store_its_pages_and_both_genders():
    row = dict(
        NO_GENDER,
        tags=["Womens", "Mens", "Kids", "Toddler", "Baby"],
        category_pages=["https://gap.example/c/toddler-tees?x=1"],
        size_ranges=["tall"],
    )
    prompt = build_prompt(site_facts(row))
    assert "Store: Gap\n" in prompt
    assert "Category pages: /c/toddler-tees\n" in prompt
    assert "Store gender: kids, mens, womens\n" in prompt
    assert "Store kids section: toddler, baby\n" in prompt
    assert "Store size range: tall\n" in prompt


def test_empty_gender_asks_a_short_second_question_for_the_empty_priority_fields():
    client, calls = make_client(
        [
            reply(category="tops", colour_family="blue", size_range="plus"),
            reply(gender="womens", size_range="maternity", category="shoes"),
        ]
    )
    described = dict(NO_GENDER, description="plus size tee")
    timing = TagTiming()
    tags = tag_one(client, site_facts(described), lambda u: "IMG", timing)
    assert (tags["gender"], tags["size_range"], tags["category"]) == ("womens", "plus", "tops")
    second = calls[1]["messages"][0]["content"]
    assert '"gender"' in second and '"kids_section"' in second
    assert '"size_range": "one of' not in second and '"category"' not in second
    assert len(second) < len(calls[0]["messages"][0]["content"])
    assert calls[1]["think"] is False and calls[1]["messages"][0]["images"]
    assert timing.asked_again and not timing.retried


def test_a_store_gender_needs_no_second_question():
    client, calls = make_client([reply(category="tops")])
    tag_one(client, site_facts(ROW), lambda u: None)
    assert len(calls) == 1


def test_second_answer_outside_the_list_is_dropped_and_counted():
    client, _ = make_client([reply(category="tops"), reply(gender="female")])
    result = enrich(FakeStorage([NO_GENDER]), client, fetch_image=lambda u: None)
    assert result.tagged == 1 and result.second_questions == 1
    assert result.dropped == {("gender", "female"): 1}


def test_a_bad_second_answer_keeps_the_first_one():
    client, _ = make_client([reply(category="tops"), {"message": {"content": "no"}}])
    storage = FakeStorage([NO_GENDER])
    assert enrich(storage, client, fetch_image=lambda u: None).tagged == 1
    assert storage.saved[0]["tags"]["category"] == "tops"


@pytest.mark.parametrize(("first_seconds", "timeouts"), [(45.0, [60, 15.0]), (60.0, [60])])
def test_second_question_stays_inside_the_time_limit(first_seconds, timeouts):
    clock, seen = FakeClock(), []

    def transport(url, payload, timeout):
        seen.append(timeout)
        clock.now += first_seconds
        return reply(category="tops")

    client, _ = make_client([])
    client._post = transport
    tag_one(client, site_facts(NO_GENDER), lambda u: None, clock=clock)
    assert seen == timeouts


def test_products_with_no_store_gender_are_tagged_first_in_turns():
    rows = [
        dict(ROW, id=i, store=store, item_name=f"Tee {i}x", tags=tags)
        for i, store, tags in [
            (1, "Aa", ["Womens"]),
            (2, "Aa", []),
            (3, "Aa", []),
            (4, "Bb", ["Mens", "Womens"]),
            (5, "Bb", []),
        ]
    ]
    client, seen = _product_client()
    enrich(FakeStorage(rows), client, fetch_image=lambda u: None)
    first_calls = [p for p in seen if p.startswith("You tag")]
    assert [int(p.split("Tee ")[1].split("x")[0]) for p in first_calls] == [2, 5, 3, 1, 4]


def test_new_version_does_not_make_a_tagged_product_due():
    same = dict(ROW, content_hash=content_hash(site_facts(ROW)))
    richer = dict(same, size_ranges=["plus"], category_pages=["http://s/c/x"])
    changed = dict(same, id=8, description="new text")
    storage = FakeStorage([richer, changed])
    client, _ = make_client([reply(category="tops")])
    result = enrich(storage, client, fetch_image=lambda u: None)
    assert (result.tagged, result.skipped) == (1, 1)
    assert storage.saved[0]["product_id"] == 8


def test_storage_gives_each_product_its_size_ranges_and_category_pages():
    row = next(CappedStorage(CappedClient(3)).list_for_enrichment(["Gap"]))
    assert (row["size_ranges"], row["category_pages"]) == ([], ["http://s/c/1"])
