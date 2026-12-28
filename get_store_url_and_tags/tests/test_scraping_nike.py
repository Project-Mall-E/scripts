"""Tests for scraping.scrapers.nike: names, prices, images, loading more, tags and the store entry."""

import asyncio
import json
import re
from decimal import Decimal
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from protego import Protego

from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.tagging import TagExtractor, TagNormalizer

FIXTURE = Path(__file__).parent / "fixtures" / "nike" / "womens-shoes.html"
STORES = Path(__file__).parent.parent / "config" / "stores.json"
ROBOTS = Path(__file__).parent / "data" / "nike_robots.txt"
IMAGE = "https://static.nike.com/a/images/t_web_pw_592_v2/f_auto/u_abc,c_scale,w_1.0"


def _card(slug: str, subtitle: str, current: str, original: str | None = None) -> str:
    href = f"https://www.nike.com/t/{slug}/AB1234-001"
    struck = f'<div class="product-price is--striked-out">{original}</div>' if original else ""
    return f"""
    <div data-testid="product-card">
      <a data-testid="product-card__link-overlay" href="{href}">x</a>
      <img class="product-card__hero-image" src="{IMAGE}/{slug}.png" srcset="{IMAGE}/a.png 318w">
      <img src="{IMAGE}/{slug}-other-color.png">
      <div class="product-card__title">Nike Solo Fleece</div>
      <div class="product-card__subtitle">{subtitle}</div>
      <div data-testid="product-card__price">
        <div class="product-price is--current-price">{current}</div>{struck}
      </div>
    </div>"""


def _parse(*cards: str):
    soup = BeautifulSoup("".join(cards), "html.parser")
    return get_scraper_for_store("Nike").parse_html(soup, ["Womens", "Tops"])


def test_marked_down_card_has_the_current_and_the_original_price() -> None:
    [product] = _parse(_card("hoodie", "Women's Hoodie", "$42.97", "$65"))

    assert product.item_name == "Nike Solo Fleece Women's Hoodie"
    assert product.price == "$65 $42.97"
    assert product.price_amount == Decimal("42.97")
    assert product.original_price_amount == Decimal("65")


def test_card_with_one_price_has_no_original_price() -> None:
    [product] = _parse(_card("crew", "Men's Crew", "$55"))

    assert product.price_amount == Decimal("55")
    assert product.original_price_amount is None


def test_only_the_main_image_is_kept_and_its_commas_stay() -> None:
    [product] = _parse(_card("jogger", "Men's Joggers", "$60"))

    assert product.item_image_links == [f"{IMAGE}/jogger.png"]


def test_gift_cards_are_skipped() -> None:
    gift = _card("digital-gift-card", "Emailed", "$25").replace("AB1234-001", "GIFTCARD-D7491")

    [product] = _parse(gift, _card("tee", "Women's T-Shirt", "$30"))

    assert product.item_name == "Nike Solo Fleece Women's T-Shirt"


class _Page:
    """A page whose grid gets a new product after a scroll, or never does."""

    def __init__(self, grows: bool):
        self.grows = grows
        self.scripts: list[str] = []
        self.seen: list[str] | None = None

    async def evaluate(self, script: str):
        self.scripts.append(script)
        return ["https://www.nike.com/t/one/AB1234-001"]

    async def wait_for_function(self, script: str, arg: list[str], **_options):
        self.seen = arg
        if not self.grows:
            raise PlaywrightTimeoutError("no new product")


@pytest.mark.parametrize("grows", [True, False])
def test_load_more_scrolls_and_stops_when_no_new_product_appears(grows: bool) -> None:
    page = _Page(grows)

    assert asyncio.run(get_scraper_for_store("Nike").load_more(page, 0)) is grows
    assert "scrollTo" in page.scripts[-1] and "- 1200" in page.scripts[-1]
    # Without the step up, a page that already sits at that spot does not scroll and loads nothing.
    assert "scrollTo(0, 0)" in page.scripts[-2]
    assert page.seen == ["https://www.nike.com/t/one/AB1234-001"]


def _store() -> dict:
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    return next(s for s in stores if s["name"] == "Nike")


def _disallowed(url: str) -> bool:
    robots = Protego.parse(ROBOTS.read_text(encoding="utf-8"))
    return not robots.can_fetch(url, "ClothingAggregatorBot")


def test_robots_wildcard_rules_are_matched() -> None:
    assert _disallowed("https://www.nike.com/w/womens-5e1x6z1z2z3z4z5")
    assert _disallowed("https://www.nike.com/us/p/anything")
    assert _disallowed("https://www.nike.com/us/member/inbox")
    assert not _disallowed("https://www.nike.com/w/womens-tops-9om13")


def test_no_listed_page_breaks_robots_txt() -> None:
    listed = _store()["category_allow_list"]

    assert len(set(listed)) == len(listed)
    assert [url for url in listed if _disallowed(url)] == []


def test_listed_pages_cover_all_four_groups_within_the_budget() -> None:
    store = _store()
    listed = store["category_allow_list"]
    slugs = [url.removeprefix("https://www.nike.com/w/") for url in listed]

    assert {slug.split("-")[0] for slug in slugs} == {"womens", "mens", "girls", "boys"}
    assert [s for s in slugs if re.search(r"equipment|bags|sale|gift", s)] == []
    assert len(listed) * store["max_pages"] <= 500


def _tags(url: str) -> list[str]:
    return TagNormalizer().normalize(TagExtractor().extract(url=url))


def test_every_listed_page_gets_a_clothing_type_tag() -> None:
    types = set(TagExtractor().rules["category"])

    untyped = [u for u in _store()["category_allow_list"] if not types & set(_tags(u))]

    # "Big & Tall Clothing" holds every type: its products get them from their names.
    assert untyped == ["https://www.nike.com/w/mens-big-tall-clothing-6ymx6zau499znik1"]


@pytest.mark.parametrize(
    ("slug", "expected"),
    [
        ("womens-vests-5e1x6z5mq3h", ["Womens", "Outerwear"]),
        ("mens-polos-9uaqmznik1", ["Mens", "Tops"]),
        ("girls-jerseys-3a41ez3aqeg", ["Kids", "Tops", "Girls"]),
        ("boys-tracksuits-1ll2wz1onra", ["Kids", "Sets", "Boys"]),
    ],
)
def test_vest_polo_jersey_and_tracksuit_pages_are_tagged(slug: str, expected: list[str]) -> None:
    assert _tags(f"https://www.nike.com/w/{slug}") == expected


def test_jersey_the_fabric_adds_no_tops_tag() -> None:
    assert _tags("https://example.com/womens/jersey-dresses") == ["Womens", "Dresses"]


def _shoe_pages() -> list[str]:
    return [u for u in _store()["category_allow_list"] if re.search(r"shoes|sandals", u)]


def test_the_main_shoe_page_of_each_group_is_listed() -> None:
    main = ["womens-shoes-5e1x6zy7ok", "mens-shoes-nik1zy7ok"]
    main += ["girls-shoes-3aqegzy7ok", "boys-shoes-1onrazy7ok"]

    assert {f"https://www.nike.com/w/{slug}" for slug in main} <= set(_shoe_pages())


def test_every_listed_shoe_page_gets_the_shoes_tag() -> None:
    assert len(_shoe_pages()) == 26
    assert [u for u in _shoe_pages() if "Shoes" not in _tags(u)] == []


def test_shoe_page_fixture_gives_every_card() -> None:
    soup = BeautifulSoup(FIXTURE.read_text(encoding="utf-8"), "html.parser")
    products = get_scraper_for_store("Nike").parse_html(soup, ["Womens", "Shoes"])

    assert len({p.item_link for p in products}) == len(products) == 12
    assert all(p.item_name and p.price_amount and p.item_image_links for p in products)
    assert (products[1].item_name, products[1].price, products[1].item_link) == (
        "Nike Zoom Vomero 5 Women's Shoes",
        "$170",
        "https://www.nike.com/t/zoom-vomero-5-womens-shoes-81TPKW/IR4327-101",
    )
