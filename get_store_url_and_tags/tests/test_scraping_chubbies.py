"""Chubbies parser, paging and tag tests (offline: a saved page, hand-made cards, robots.txt)."""

import asyncio
import json
from decimal import Decimal
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from protego import Protego

from get_store_url_and_tags.scraping.card_scraper import CardScraper
from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.tagging import TagExtractor, TagNormalizer

STORES = Path(__file__).parent.parent / "config" / "stores.json"
FIXTURES = Path(__file__).parent / "fixtures" / "chubbies"
SITE = "https://www.chubbiesshorts.com/collections/"
FILES = "https://cdn.shopify.com/s/files/1/0077/0432/files/"


def _store() -> dict:
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    return next(s for s in stores if s["name"] == "Chubbies")


def _saved() -> BeautifulSoup:
    page = (FIXTURES / "short-sleeve-shirts.html").read_text(encoding="utf-8")
    return BeautifulSoup(page, "html.parser")


def _card(handle: str, style: str, price: str = "$10", was: str = "", media: str = "") -> str:
    before = f'<span class="_compareAtPrice_x">{was}</span>' if was else ""
    media = media or f'<img src="{FILES}{handle}.webp?v=1&amp;width=100&amp;crop=center">'
    return f"""
    <div class="_productCard_a _gridCell_b" data-cnstrc-item-id="{handle}">
      <a href="/products/{handle}?variant=1">{media}</a>
      <h3>{style}</h3><p class="_title_c">The {handle}</p>
      <div class="_productCardPrice_d">{before}<span class="mainPrice">{price}</span></div>
    </div>"""


def _parse(html: str):
    return _scraper().parse_html(BeautifulSoup(html, "html.parser"), [])


def _scraper():
    return get_scraper_for_store("Chubbies")


def test_the_saved_page_gives_every_product() -> None:
    products = _scraper().parse_html(_saved(), ["Tops"])

    assert len(products) == 20
    first = products[0]
    assert (first.item_name, first.price, first.item_link) == (
        "Resort Weave Friday Shirt - The Great Grand Poppy",
        "$64.50",
        "https://www.chubbiesshorts.com/products/the-great-grand-poppy-resort-weave-friday-shirt",
    )
    assert first.item_image_links[0] == f"{FILES}PDP_603263-01_1.webp?v=1788366361&width=900"
    assert all(p.item_image_links for p in products)
    assert sum(p.original_price_amount is not None for p in products) == 4


def test_a_marked_down_card_has_both_prices_and_a_plain_card_has_one() -> None:
    down, plain = _parse(_card("aa", "Short", "$40.00", was="$84.50") + _card("bb", "Short"))

    assert (down.price_amount, down.original_price_amount) == (Decimal("40.00"), Decimal("84.50"))
    assert down.price == "$84.50 $40.00"
    assert (plain.price, plain.original_price_amount) == ("$10", None)


def test_a_video_card_gives_its_still_picture_and_the_link_has_no_query() -> None:
    video = f'<video poster="{FILES}still.jpg?v=7"><source src="{FILES}clip.mp4"></video>'

    [product] = _parse(_card("cc", "Rec Tee", media=video))

    assert product.item_image_links == [f"{FILES}still.jpg?v=7&width=900"]
    assert product.item_link == "https://www.chubbiesshorts.com/products/cc"


def test_a_carousel_card_and_a_gift_card_are_not_products() -> None:
    carousel = _card("aa", "Short").replace("_gridCell_b", "_customSwiperSlide_b")

    assert _parse(carousel + _card("gift-card", "Digital Gift Card")) == []


def test_paging_follows_the_next_number_and_stops_at_the_last_page() -> None:
    url = SITE + "short-sleeve-shirts"
    scraper = _scraper()

    assert scraper.next_page_url(_saved(), url) == url + "?page=2"
    links = '<a class="_crawlerLink_x" href="/collections/a?page=3">more</a>'
    links += '<a class="_crawlerLink_x" href="/collections/a">previous</a>'
    soup = BeautifulSoup(links, "html.parser")
    assert scraper.next_page_url(soup, SITE + "a?page=2") == SITE + "a?page=3"
    assert scraper.next_page_url(soup, SITE + "a?page=3") is None


def _scrape(monkeypatch, slug: str, handle: str, style: str) -> list[str]:
    """The tags from scrape() on one hand-made page, with the tags discovery reads from the address."""

    async def fake(self, page, url, page_tags, *args, **kwargs):
        soup = BeautifulSoup(_card(handle, style), "html.parser")
        return self.parse_html(soup, page_tags)

    monkeypatch.setattr(CardScraper, "scrape", fake)
    tags = TagNormalizer().normalize(TagExtractor().extract(SITE + slug))
    [product] = asyncio.run(_scraper().scrape(None, SITE + slug, tags))
    assert product.categories == [{"url": SITE + slug, "tags": product.tags}]
    return sorted(product.tags)


@pytest.mark.parametrize(
    ("slug", "handle", "style", "expected"),
    [
        (
            "all-casual-shorts",
            "the-a",
            "Comfort Open Hem Sweatpants",
            ["Bottoms", "Casual", "Mens"],
        ),
        ("the-sport-shorts", "the-a", "Mesh Court Short", ["Activewear", "Mens", "Shorts"]),
        ("clearance", "the-a", "Clearance Short Sleeve T-Shirt", ["Mens", "Sale", "T-Shirts"]),
        ("the-swim-trunks", "the-a", "Classic Swim Trunk", ["Mens", "Swimwear"]),
        ("the-swim-trunks", "the-a", "Swim Short", ["Mens", "Shorts", "Swimwear"]),
        ("t-shirts", "the-a", "Crew Neck T-Shirt", ["Mens", "T-Shirts"]),
        ("the-outerwear", "the-a", "Comfort Crewneck", ["Mens", "Sweaters"]),
        ("the-outerwear", "the-a", "Cloud-10 Hoodie", ["Mens", "Sweaters"]),
        ("kids-swim", "the-lil-a", "Toddler Rash Guard", ["Kids", "Swimwear"]),
        ("clearance", "the-a-youth", "Performance Polo", ["Kids", "Sale", "Tops"]),
        ("accessories-extras", "the-a", "Dad Hat", ["Accessories", "Mens"]),
        ("accessories-extras", "the-a", "Robe", ["Mens", "Sleepwear"]),
        ("accessories-extras", "the-a", "Mystery Box", ["Accessories", "Mens"]),
    ],
)
def test_each_product_gets_the_group_and_type(monkeypatch, slug, handle, style, expected) -> None:
    assert _scrape(monkeypatch, slug, handle, style) == expected


def test_every_listed_page_is_allowed_by_the_saved_robots_rules() -> None:
    rules = Protego.parse((FIXTURES / "robots.txt").read_text(encoding="utf-8"))
    pages = _store()["category_allow_list"]

    assert pages
    assert len(pages) == len(set(pages))
    assert all(url.startswith(SITE) for url in pages)
    assert all(rules.can_fetch(url, "ClothingAggregatorBot") for url in pages)
    assert rules.can_fetch(SITE + "youth?page=2", "ClothingAggregatorBot")
