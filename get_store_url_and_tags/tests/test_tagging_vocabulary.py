"""One table of tag keywords feeds both the extractor and the normalizer."""

from get_store_url_and_tags.tagging.normalizer import TAG_HIERARCHY, TAG_SYNONYMS, TagNormalizer
from get_store_url_and_tags.tagging.rules import TagExtractor
from get_store_url_and_tags.tagging.vocabulary import NORMALIZE_ONLY, TAG_VOCABULARY


def _canonicals() -> list[str]:
    return [tag for tags in TAG_VOCABULARY.values() for tag in tags]


def test_every_canonical_tag_has_a_synonym_entry() -> None:
    missing = [tag for tag in _canonicals() if tag not in TAG_SYNONYMS]
    assert missing == []


def test_every_canonical_tag_has_a_hierarchy_rank() -> None:
    assert [t for t in _canonicals() if t not in TAG_HIERARCHY] == []
    assert [t for t in TAG_HIERARCHY if t not in _canonicals()] == []


def test_every_keyword_normalizes_to_its_canonical_tag() -> None:
    n = TagNormalizer()
    sections = {kw for kws in TAG_VOCABULARY["section"].values() for kw in kws}
    for dimension, tags in TAG_VOCABULARY.items():
        for canonical, keywords in tags.items():
            for kw in keywords:
                # "girls" also names Kids; alone it normalizes to the narrower section.
                if dimension != "gender" or kw not in sections:
                    assert n.normalize_tag(kw) == canonical, kw


def test_normalize_only_words_are_not_extractor_keywords() -> None:
    for canonical, words in NORMALIZE_ONLY.items():
        keywords = {k for tags in TAG_VOCABULARY.values() for k in tags.get(canonical, [])}
        assert keywords.isdisjoint(words)


def test_keywords_with_hyphen_edges_are_gone() -> None:
    # URL hyphens become spaces before matching, so "w-" and "m-" could never match.
    for tags in TAG_VOCABULARY.values():
        for keywords in tags.values():
            assert not [k for k in keywords if k.endswith("-")]


def test_former_rules_only_keywords_now_normalize() -> None:
    n = TagNormalizer()
    assert n.normalize_tag("promo") == "Sale"
    assert n.normalize_tag("deals") == "Sale"
    assert n.normalize_tag("boardshorts") == "Swimwear"


def test_short_sleeve_is_not_shorts() -> None:
    assert "Shorts" not in TagExtractor().extract("https://x.com/mens/short-sleeve-tops")
