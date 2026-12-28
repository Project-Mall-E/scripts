import json

from get_store_url_and_tags.enrichment.vocab import SINGLE_FIELDS
from get_store_url_and_tags.eval.classifier_eval import DEFAULT_SET, FIELDS, report, score


def test_score_counts_a_guess_on_an_unlabelled_product_against_precision():
    items = [
        {"link": "a", "store": "Gap", "gender": "womens"},
        {"link": "b", "store": "Gap", "gender": None},
        {"link": "c", "store": "Gap", "gender": "mens"},
        {"link": "d", "store": "Gap", "kids_section": ["boys", "baby"]},
    ]
    answers = {
        "a": {"gender": "womens"},
        "b": {"gender": "mens"},
        "c": {"gender": None},
        "d": {"kids_section": "baby"},
    }
    out = score(items, answers)
    assert (out["gender"]["precision"], out["gender"]["coverage"]) == (0.5, 0.5)
    assert (out["kids_section"]["precision"], out["kids_section"]["coverage"]) == (1.0, 1.0)
    assert out["size_range"]["precision"] is None
    assert "NO STORE GENDER (n=4)" in report(items, answers)


def test_the_labelled_set_is_large_and_covers_every_value():
    items = json.loads(DEFAULT_SET.read_text())["products"]
    assert len(items) >= 200
    assert len({i["link"] for i in items}) == len(items)
    assert len({i["store"] for i in items}) >= 16
    for item in items:
        assert set(item) == {"store", "name", "link", *FIELDS}
    for name in FIELDS:
        seen = set()
        for item in items:
            value = item[name]
            seen.update(value if isinstance(value, list) else [value])
        assert seen - {None} <= set(SINGLE_FIELDS[name])
        # No store says "standard": it is never a label.
        assert set(SINGLE_FIELDS[name]) - {"standard"} <= seen
