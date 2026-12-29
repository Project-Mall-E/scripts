"""Each clothing word gives its type, and every listed store page gets one."""

import json
from pathlib import Path

import pytest

from get_store_url_and_tags.tagging import TagExtractor, TagNormalizer

STORES = Path(__file__).parents[1] / "config" / "stores.json"
# These list everything a store sells to one group, so no single clothing type is correct.
ALL_PRODUCT_PAGES = {
    "https://www.abercrombie.com/shop/us/womens",
    "https://www.abercrombie.com/shop/us/mens",
}
# Pages whose address names no clothing type; the store's parser adds it.
TYPED_BY_PARSER = {
    "https://www.chubbiesshorts.com/collections/nfl-clearance",
    "https://www.chubbiesshorts.com/collections/clearance",
    "https://bonobos.com/collections/final-sale",
    "https://www.birkenstock.com/us/little-kids/back-strap/",
    "https://www.drmartens.com/us/en/kids/junior/c/03240000",
    "https://www.stevemadden.com/collections/womens-booties",
    "https://www.stevemadden.com/collections/womens-wedges",
    "https://www.stevemadden.com/collections/mens-casual",
    "https://www.stevemadden.com/collections/kids-slippers",
    "https://www.untuckit.com/collections/womens-collection",
    "https://www.untuckit.com/collections/sale",
    "https://www.untuckit.com/collections/womens-sale",
    "https://www.untuckit.com/collections/shop-all-mens",
    "https://mackweldon.com/collections/sale",
    "https://www.buckmason.com/collections/mens-all",
    "https://www.buckmason.com/collections/womens-all",
    "https://mackweldon.com/collections/everything-but-markdowns",
    "https://www.psychobunny.com/collections/sale",
    "https://www.psychobunny.com/collections/big-and-tall",
    "https://www.johnnie-o.com/collections/big-and-tall-1",
    "https://www.johnnie-o.com/collections/boys-golf-gear",
    "https://www.johnnie-o.com/collections/custom-surfer-logo-collection",
    "https://www.johnnie-o.com/collections/mens-layering",
}

WORDS = {
    "Tops": [
        "polo", "polos", "jersey", "jerseys", "tank", "tanks", "cami", "camis", "tunic", "tunics",
        "henley", "henleys", "flannel", "flannels", "thermal", "thermals",
    ],
    "Bottoms": ["chinos", "jogger", "joggers", "tights", "capri", "capris", "overall", "overalls"],
    "Skirts": ["skort", "skorts"],
    "Outerwear": ["vest", "vests", "trench", "trenches", "fleece", "fleeces"],
    "Sweaters": ["knitwear", "sweats"],
    "Sleepwear": ["sleep", "lounge", "lounges", "onesie", "onesies"],
    "Accessories": ["sock", "socks", "hosiery"],
    "Suits": ["suit", "suits", "suiting"],
    "Sets": [
        "tracksuit", "tracksuits", "matching-set", "matching-sets", "sweat-set", "sweat-sets",
        "coordinated-set", "coordinated-sets",
    ],
}  # fmt: skip


def _tags(url: str) -> list[str]:
    return TagNormalizer().normalize(TagExtractor().extract(url=url))


def _types(slug: str) -> set[str]:
    types = set(TagExtractor().rules["category"])
    return types & set(_tags(f"https://x.com/shop/{slug}"))


@pytest.mark.parametrize(
    ("word", "expected"), [(word, tag) for tag, words in WORDS.items() for word in words]
)
def test_word_gives_its_type(word: str, expected: str) -> None:
    assert _types(word) == {expected}


@pytest.mark.parametrize(
    ("slug", "expected"),
    [
        ("dress-pants", {"Bottoms"}),
        ("dress-pant", {"Bottoms"}),
        ("dress-shirts", {"Tops"}),
        ("dress-shirt", {"Tops"}),
        ("dress-shoes", {"Shoes"}),
        ("dress-shoe", {"Shoes"}),
        ("dresses", {"Dresses"}),
        ("sweater-dresses", {"Dresses", "Sweaters"}),
        ("shirt-dresses", {"Dresses", "Tops"}),
        ("linen-jersey", set()),
        ("linen-jersey-dresses", {"Dresses"}),
        ("jersey-dresses", {"Dresses"}),
        ("jersey-shorts", {"Shorts"}),
        ("football-jersey", {"Tops"}),
        ("swimsuits", {"Swimwear"}),
        ("swim-suits", {"Swimwear"}),
        ("jumpsuits", {"Dresses"}),
        ("short-sleeve", set()),
        ("gift-sets", set()),
        ("tight-fit", set()),
    ],
)
def test_phrases_and_words_that_must_not_match(slug: str, expected: set[str]) -> None:
    assert _types(slug) == expected


# Size range pages with every type on them: their products get the types from their names.
UMBRELLA_RANGE_PAGES = {
    "https://bananarepublic.gap.com/browse/women/petites?cid=1178236",
    "https://bananarepublic.gap.com/browse/women/tall?cid=1008735",
    "https://edikted.com/collections/petite",
    "https://edikted.com/collections/tall",
    "https://oldnavy.gap.com/browse/women/petite?cid=3054307",
    "https://oldnavy.gap.com/browse/women/tall?cid=3054308",
    "https://skims.com/collections/maternity-wear",
    "https://www.jcrew.com/dplp/womens-petite-clothing",
    "https://www.nike.com/w/mens-big-tall-clothing-6ymx6zau499znik1",
}


def test_every_listed_page_of_every_store_gets_a_clothing_type() -> None:
    types = set(TagExtractor().rules["category"])
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    listed = [
        (store["name"], url)
        for store in stores
        for key in ("category_allow_list", "seed_urls")
        for url in store.get(key, [])
    ]

    untyped = {url for _, url in listed if not types & set(_tags(url))}

    assert listed
    assert untyped == ALL_PRODUCT_PAGES | TYPED_BY_PARSER | UMBRELLA_RANGE_PAGES
