"""The size range pages of each store: robots.txt, the tags and range of each page, the budget."""

from pathlib import Path

import pytest
from protego import Protego

from get_store_url_and_tags.config import load_config
from get_store_url_and_tags.discovery.pipeline import tag_urls
from get_store_url_and_tags.models import DiscoveredURL, Product
from get_store_url_and_tags.tagging import TagExtractor, TagNormalizer
from get_store_url_and_tags.tagging.size_ranges import (
    add_name_types,
    name_types,
    page_size_ranges,
)

ROBOTS = Path(__file__).parent / "data" / "robots"
STORES = {s.name: s for s in load_config().stores}


def _group(store: str, base: str, gender: str, size_range: str, pages: dict[str, str]) -> list:
    """One case per page; `pages` maps the path after `base` to its clothing types."""
    return [
        (store, base + path, [gender, *filter(None, types.split(","))], size_range)
        for path, types in pages.items()
    ]


NIKE = "https://www.nike.com/w/"
GAP = "https://www.gap.com/browse/maternity/"
OLD_NAVY = "https://oldnavy.gap.com/browse/"
BANANA = "https://bananarepublic.gap.com/browse/"
ABERCROMBIE = "https://www.abercrombie.com/shop/us/"
JCREW = "https://www.jcrew.com/"
PRINCESS = "https://us.princesspolly.com/collections/"
GYMSHARK = "https://www.gymshark.com/collections/"
VUORI = "https://vuoriclothing.com/collections/"
EDIKTED = "https://edikted.com/collections/"
SKIMS = "https://skims.com/collections/"

# An empty type means an umbrella page: the types come from the product names.
PAGES = [
    *_group(
        "Nike",
        NIKE,
        "Womens",
        "plus",
        {
            "womens-plus-size-tops-t-shirts-5e1x6z8mjm2z9om13": "Tops",
            "womens-plus-size-hoodies-and-pullovers-5e1x6z6rivez8mjm2": "Sweaters",
            "womens-plus-size-pants-and-tights-2kq19z5e1x6z8mjm2": "Bottoms",
            "womens-plus-size-tights-leggings-29sh2z5e1x6z8mjm2": "Bottoms",
            "womens-plus-size-shorts-38fphz5e1x6z8mjm2": "Shorts",
            "womens-plus-size-sports-bras-40qgmz5e1x6z8mjm2": "Activewear,Underwear",
            "womens-plus-size-jackets-vests-50r7yz5e1x6z8mjm2": "Outerwear",
            "womens-plus-size-skirts-and-dresses-5e1x6z8mjm2z8y3qp": "Dresses,Skirts",
        },
    ),
    *_group(
        "Nike",
        NIKE,
        "Womens",
        "maternity",
        {
            "womens-maternity-tops-t-shirts-5e1x6z9om13zfl9s": "Tops",
            "womens-maternity-pants-and-tights-2kq19z5e1x6zfl9s": "Bottoms",
            "womens-maternity-shorts-38fphz5e1x6zfl9s": "Shorts",
            "womens-maternity-sports-bras-40qgmz5e1x6zfl9s": "Activewear,Underwear",
        },
    ),
    *_group(
        "Nike",
        NIKE,
        "Mens",
        "big-tall",
        {
            "mens-big-tall-clothing-6ymx6zau499znik1": "",
            "mens-big-tall-pants-and-tights-2kq19zau499znik1": "Bottoms",
        },
    ),
    *_group(
        "Gap",
        GAP,
        "Womens",
        "maternity",
        {
            "dresses?cid=1008565": "Dresses",
            "jeans?cid=6013": "Jeans",
            "pants?cid=1014425": "Bottoms",
            "shorts?cid=1025764": "Shorts",
            "skirts?cid=3026780": "Skirts",
            "sweaters?cid=1019160": "Sweaters",
            "t-shirts-and-tanks?cid=6049": "Tops",
        },
    ),
    *_group(
        "OldNavy",
        OLD_NAVY,
        "Womens",
        "maternity",
        {
            "maternity/bottoms?cid=1126887": "Bottoms",
            "maternity/dresses-and-jumpsuits?cid=48687": "Dresses",
            "maternity/jeans?cid=5848": "Jeans",
            "maternity/pants?cid=5856": "Bottoms",
            "maternity/t-shirts?cid=5798": "Tops",
            "maternity/tops?cid=1090999": "Tops",
        },
    ),
    *_group("OldNavy", OLD_NAVY, "Womens", "petite", {"women/petite?cid=3054307": ""}),
    *_group("OldNavy", OLD_NAVY, "Womens", "tall", {"women/tall?cid=3054308": ""}),
    *_group(
        "BananaRepublic",
        BANANA,
        "Womens",
        "petite",
        {
            "petites/jeans?cid=5170": "Jeans",
            "petites/pants?cid=24906": "Bottoms",
            "petites/sweaters?cid=5176": "Sweaters",
            "women/petites?cid=1178236": "",
        },
    ),
    *_group("BananaRepublic", BANANA, "Womens", "tall", {"women/tall?cid=1008735": ""}),
    *_group(
        "BananaRepublic",
        BANANA,
        "Mens",
        "tall",
        {
            "mens-tall/blazers?cid=1127361": "Outerwear",
            "mens-tall/casual-shirts?cid=1126983": "Tops,Casual",
            "mens-tall/coats-and-jackets?cid=1127084": "Outerwear",
            "mens-tall/polos?cid=1126984": "Tops",
            "mens-tall/suits?cid=1127089": "Suits",
            "mens-tall/sweaters?cid=1127081": "Sweaters",
            "mens-tall/tee-shop?cid=1126987": "T-Shirts",
        },
    ),
    *_group(
        "Abercrombie",
        ABERCROMBIE,
        "Womens",
        "petite",
        {"womens-petite-dresses-dresses-and-jumpsuits": "Dresses"},
    ),
    *_group(
        "Abercrombie",
        ABERCROMBIE,
        "Womens",
        "maternity",
        {"womens-bottoms-maternity-jeans-jeans": "Bottoms,Jeans"},
    ),
    *_group("Abercrombie", ABERCROMBIE, "Mens", "tall", {"mens-tall-tops-tops": "Tops"}),
    *_group("JCrew", JCREW, "Womens", "petite", {"dplp/womens-petite-clothing": ""}),
    *_group(
        "PrincessPolly",
        PRINCESS,
        "Womens",
        "plus",
        {
            "curve-tops": "Tops",
            "curve-bottoms": "Bottoms",
            "curve-dresses": "Dresses",
            "princess-polly-curve": "",
        },
    ),
    *_group("PrincessPolly", PRINCESS, "Womens", "petite", {"princess-polly-petite": ""}),
    *_group("PrincessPolly", PRINCESS, "Womens", "tall", {"princess-polly-tall": ""}),
    *_group("Edikted", EDIKTED, "Womens", "petite", {"petite": ""}),
    *_group("Edikted", EDIKTED, "Womens", "tall", {"tall": ""}),
    *_group("Gymshark", GYMSHARK, "Womens", "petite", {"petite-leggings/womens": "Bottoms"}),
    *_group("Gymshark", GYMSHARK, "Womens", "tall", {"tall-leggings/womens": "Bottoms"}),
    *_group("Vuori", VUORI, "Womens", "petite", {"womens-petite-bottoms": "Bottoms"}),
    *_group("Vuori", VUORI, "Womens", "tall", {"womens-tall-bottoms": "Bottoms"}),
    *_group("Skims", SKIMS, "Womens", "maternity", {"maternity-wear": ""}),
]


@pytest.mark.parametrize(("store", "url", "tags", "size_range"), PAGES)
def test_range_page_is_listed_allowed_and_tagged(store, url, tags, size_range) -> None:
    definition = STORES[store]
    if definition.category_allow_list:  # a store without one reads every page it finds
        assert url in definition.category_allow_list
    robots = Protego.parse((ROBOTS / f"{store}.txt").read_text(encoding="utf-8"))
    assert robots.can_fetch(url, "ClothingAggregatorBot")

    [link] = tag_urls(
        [DiscoveredURL(url=url, store_name=store)],
        TagExtractor(),
        TagNormalizer(),
        {store: definition.default_gender},
    )
    if definition.default_gender and definition.default_gender not in link.tags:
        link.tags.insert(0, definition.default_gender)  # apply_gender adds it to the products

    assert link.tags == tags
    assert page_size_ranges(store, url) == [size_range]


@pytest.mark.parametrize("store", sorted({page[0] for page in PAGES}))
def test_listed_pages_fit_the_daily_budget(store) -> None:
    definition = STORES[store]
    budget = definition.daily_page_budget or 500

    assert len(definition.category_allow_list) * definition.max_pages <= budget


def _product(name: str, store: str = "OldNavy") -> Product:
    return Product(
        store=store,
        item_name=name,
        item_image_links=[],
        item_link="https://example.com/x",
        price=None,
        tags=["Womens"],
        categories=[{"url": "https://example.com/c", "tags": ["Womens"]}],
    )


def test_umbrella_page_takes_the_types_from_each_name() -> None:
    jeans, unknown = _product("High-Waisted OG Straight Jeans"), _product("The Weekender")

    add_name_types([jeans, unknown], "OldNavy", f"{OLD_NAVY}women/petite?cid=3054307", ["Womens"])

    assert jeans.tags == jeans.categories[0]["tags"] == ["Womens", "Jeans"]
    assert unknown.tags == ["Womens"]


@pytest.mark.parametrize(
    ("url", "page_tags"),
    [
        (f"{OLD_NAVY}women/jeans?cid=85729", ["Womens"]),  # no size range
        (f"{GAP}dresses?cid=1008565", ["Womens", "Dresses"]),  # the page names its type
    ],
)
def test_name_types_are_only_for_umbrella_range_pages(url, page_tags) -> None:
    product = _product("Denim Jacket")

    add_name_types([product], "OldNavy", url, page_tags)

    assert product.tags == ["Womens"]


def test_page_without_tags_is_dropped_unless_it_names_only_a_range() -> None:
    urls = [
        DiscoveredURL(url=f"{EDIKTED}petite", store_name="NoDefault"),
        DiscoveredURL(url=f"{EDIKTED}brand-story", store_name="Edikted"),
        DiscoveredURL(url=f"{PRINCESS}curve-halloween", store_name="PrincessPolly"),
        DiscoveredURL(url=f"{PRINCESS}valentines-day-curve", store_name="PrincessPolly"),
    ]

    genders = {"Edikted": "Womens", "PrincessPolly": "Womens"}

    assert tag_urls(urls, TagExtractor(), TagNormalizer(), genders) == []


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Frog-Button Denim Jacket", ["Outerwear"]),
        ("High-Waisted Fleece-Lined Leggings", ["Bottoms"]),
        ("Low-Rise Boot-Cut Jeans", ["Jeans"]),
        ("Avriana Off Shoulder T-Shirt Mini Dress Black Curve", ["Dresses"]),
        ("Petite Cosmo pant in wool-blend flannel", ["Bottoms"]),
        ("Sunday Sleep Knit Jersey Pant Set for Women", ["Sets"]),
        ("Hug Double-Layer Short-Sleeve Top", ["Tops"]),
        ("Two Lovers Low Rise Short Black Tall", ["Shorts"]),
        ("FITS EVERYBODY maternity high-waisted brief 5-pack", ["Underwear"]),
        ("Yumiko Scoop Playsuit Black Tall", ["Dresses"]),
        ("Swim Breaker Boxer Volley Shorts", ["Shorts", "Swimwear"]),
        ("Triangle Bikini Top Black Petite", ["Tops", "Swimwear"]),
        ("Longline Open-Front Wrap", []),
    ],
)
def test_name_types_come_from_the_last_garment_word(name, expected) -> None:
    assert name_types(name) == expected
