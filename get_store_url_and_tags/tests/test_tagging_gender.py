import asyncio

import pytest

from get_store_url_and_tags.config import load_config
from get_store_url_and_tags.models import Product, StoreLink
from get_store_url_and_tags.scraping.orchestrator import (
    ScrapingOrchestrator,
    merge_duplicate_products,
)
from get_store_url_and_tags.tagging.gender import GENDERS, apply_gender
from get_store_url_and_tags.tagging.normalizer import TagNormalizer
from get_store_url_and_tags.tagging.rules import TagExtractor

SECTIONS = {"Girls", "Boys", "Toddler", "Baby"}
SHOP = "https://shop.test"


def _tags(path: str, name: str, default: str | None = None) -> set[str]:
    """The gender and section tags of a product seen on one page, as a run gives them."""
    url = f"{SHOP}{path}"
    page = TagNormalizer().normalize(TagExtractor().extract(url))
    product = Product("S", name, [], f"{SHOP}/p/1", "$1", list(page))
    product.categories = [{"url": url, "tags": list(page)}]
    apply_gender(product, default)
    assert set(product.tags) == set(product.categories[0]["tags"])
    return set(product.tags) & (GENDERS | SECTIONS)


@pytest.mark.parametrize(
    ("path", "name"),
    [
        ("/collections/baby-tees", "Graphic Baby Tee"),
        ("/collections/tops", "Logo Baby T-Shirt"),
        ("/collections/babydoll-tops", "Lace Babydoll Top"),
        ("/collections/dresses", "Baby Doll Mini Dress"),
        ("/collections/boyfriend-jeans", "Boyfriend Jeans"),
        ("/collections/boy-shorts", "Lace Boy Short"),
        ("/collections/girls-night-out", "Girls Night Out Top"),
        ("/collections/girls-getaway", "Girls' Night Dress"),
        ("/collections/borrowed-from-the-boys", "Borrowed From The Boys Shirt"),
        ("/collections/baby-blue-prom-dresses", "Baby Blue Gown"),
        ("/collections/christmas-gifts-for-teenage-girls", "Charm Bracelet"),
        ("/collections/graduation-dresses-for-junior-high", "Satin Dress"),
        ("/collections/tops", "Beach Boys Graphic T-Shirt"),
        ("/collections/tops", "Pretty Girls Are Kind Tee"),
        ("/collections/sweaters", "Kid Mohair Sweater"),
    ],
)
def test_a_childs_word_in_an_adult_phrase_is_not_a_child(path: str, name: str) -> None:
    assert _tags(path, name) == set()


@pytest.mark.parametrize(
    ("path", "name", "expected"),
    [
        ("/w/kids-shoes", "Nike Air Big Kids' (Girls') Shoes", {"Kids", "Girls"}),
        ("/w/boys-shoes", "Nike Little Kids' (Boys') Shoes", {"Kids", "Boys"}),
        ("/plp/girls/pajamas", "Plume infants' romper", {"Kids", "Girls", "Baby"}),
        ("/w/toddler-shoes", "Court Low Shoes", {"Kids", "Toddler"}),
        ("/browse/baby/tees", "Organic Tee", {"Kids", "Baby"}),
        ("/c/gloves", "Boys' Active Jac (Baby/Toddler)", {"Kids", "Boys", "Baby", "Toddler"}),
        ("/c/outerwear", "Girls' Hooded Jac (Child/Youth)", {"Kids", "Girls"}),
        ("/c/gloves", "Toddler Waterproof Mitten", {"Kids", "Toddler"}),
        ("/browse/girls/tees", "Babydoll Tank for Girls", {"Kids", "Girls"}),
        ("/browse/girls/tees", "Saja Boys Graphic T-Shirt For Girls", {"Kids", "Girls"}),
        ("/kids/shoes", "Kids' Sneakers", {"Kids"}),
    ],
)
def test_a_childrens_product_gets_kids_and_its_sections(
    path: str, name: str, expected: set[str]
) -> None:
    assert _tags(path, name, default="Womens") == expected


def test_a_name_for_children_replaces_the_adult_tags_of_a_mixed_page() -> None:
    assert _tags("/c/mens-womens-socks", "Kids' Crew Sock") == {"Kids"}
    assert _tags("/c/womens-and-kids-tees", "Kids' Cotton Tee") == {"Kids"}


@pytest.mark.parametrize(
    ("path", "unwanted"), [("/mens/dress/shirts", "Dresses"), ("/swim/suits", "Suits")]
)
def test_a_phrase_split_over_two_folders_is_still_read_as_one(path: str, unwanted: str) -> None:
    assert unwanted not in TagExtractor().extract(f"{SHOP}{path}")


@pytest.mark.parametrize(
    ("path", "name", "expected"),
    [
        ("/collections/tops", "Rib Top", {"Womens"}),
        ("/collections/mens-tops", "Rib Top", {"Mens"}),
        ("/collections/tops", "Men's Rib Top", {"Mens"}),
        ("/collections/tops", "Unisex Rib Top", {"Unisex"}),
        ("/collections/kids-tops", "Rib Top", {"Kids"}),
        ("/collections/mens-tops", "Women's Rib Top", {"Mens"}),
    ],
)
def test_the_default_is_used_only_when_page_and_name_give_nothing(
    path: str, name: str, expected: set[str]
) -> None:
    assert _tags(path, name, default="Womens") == expected


def test_without_a_default_nothing_is_guessed() -> None:
    assert _tags("/collections/tops", "Rib Top") == set()


def test_only_stores_with_one_adult_section_have_a_default() -> None:
    defaults = {s.name: s.default_gender for s in load_config().stores if s.default_gender}

    womens = [
        "BrandyMelville",
        "PrincessPolly",
        "Edikted",
        "Garage",
        "Skims",
        "Altar'dState",
        "KendraScott",
    ]
    assert defaults == dict.fromkeys(womens, "Womens") | {"Bonobos": "Mens"}


def test_the_default_waits_for_the_gender_of_every_page_of_a_product(monkeypatch) -> None:
    """One product on a neutral page and on a men's page is a men's product."""
    saved: list[Product] = []

    class Scraper:
        async def scrape(self, page, url, tags, **kwargs):
            link = f"{SHOP}/p/{'2' if url.endswith('dresses') else '1'}"
            product = Product("S", "Rib Top", [], link, "$1", list(tags))
            product.categories = [{"url": url, "tags": list(tags)}]
            return [product]

        def style_group_id(self, product):
            return None

    monkeypatch.setattr(
        "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store", lambda _: Scraper()
    )
    orchestrator = ScrapingOrchestrator(
        default_genders={"S": "Womens"}, save_products=lambda batch: saved.extend(batch) or []
    )
    entries = [
        StoreLink(name="S", url=f"{SHOP}/tops", tags=["Tops"]),
        StoreLink(name="S", url=f"{SHOP}/mens", tags=["Mens"]),
        StoreLink(name="S", url=f"{SHOP}/dresses", tags=["Dresses"]),
    ]

    products = asyncio.run(orchestrator._scrape_store_page(None, "S", entries))

    assert [p.tags for p in products] == [["Tops", "Mens"], ["Dresses", "Womens"]]
    assert [c["tags"] for c in products[0].categories] == [["Tops"], ["Mens"]]
    assert [c["tags"] for c in products[1].categories] == [["Dresses", "Womens"]]
    assert saved[-2:] == products


def test_a_save_during_the_run_does_not_fix_the_default_on_the_product() -> None:
    """The default given at an early save must not count as a page's gender at the next one."""

    def seen(path: str, tags: list[str]) -> Product:
        product = Product("S", "Rib Top", [], f"{SHOP}/p/1", "$1", list(tags))
        product.categories = [{"url": f"{SHOP}{path}", "tags": list(tags)}]
        return product

    scraped = [seen("/tops", ["Tops"]), seen("/new", [])]
    early, _ = merge_duplicate_products(scraped)
    apply_gender(early[0], "Womens")
    final, _ = merge_duplicate_products([*scraped, seen("/mens", ["Mens"])])
    apply_gender(final[0], "Womens")

    assert final[0].tags == ["Tops", "Mens"]
    assert [c["tags"] for c in final[0].categories] == [["Tops"], [], ["Mens"]]
