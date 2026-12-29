"""Buck Mason parser and tag tests (offline: saved cards, hand-made cards, robots.txt)."""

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
FIXTURES = Path(__file__).parent / "fixtures" / "buckmason"
SITE = "https://www.buckmason.com/collections/"
FILES = "https://cdn.shopify.com/s/files/1/0123/5065/2473/files/"
KNOWN = (
    "Jet Set Jean",
    "$208",
    Decimal("208"),
    "https://www.buckmason.com/products/d046-jet-set-jean",
)


def _store() -> dict:
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    return next(s for s in stores if s["name"] == "BuckMason")


def _saved() -> BeautifulSoup:
    return BeautifulSoup((FIXTURES / "womens-denim.html").read_text("utf-8"), "html.parser")


def _scraper():
    return get_scraper_for_store("BuckMason")


def _card(handle: str, name: str, price: str = "<span>$ 48</span>", sizes: str = "") -> str:
    return f"""
    <article class="tile-module--tile--zz9">
      <a href="/products/{handle}"><img src="{FILES}{handle}.jpg" data-src="{FILES}{handle}.jpg"></a>
      {sizes}
      <a class="tile-module--tile_link--1 tile-module--tile_title--2" href="/products/{handle}">
        {name}</a>
      <div class="tile-module--price--3">{price}</div>
    </article>"""


def _size(label: str, mark: str = "") -> str:
    return f'<button aria-label="Add size {label} to cart" class="q {mark}">{label}</button>'


def _parse(html: str):
    return _scraper().parse_html(BeautifulSoup(html, "html.parser"), [])


def test_the_saved_page_gives_every_product_and_not_the_advertising_card() -> None:
    cards = _saved().select("article")
    products = _scraper().parse_html(_saved(), ["Womens", "Jeans"])

    assert (len(cards), len(products)) == (16, 15)
    assert len({p.item_link for p in products}) == 15
    assert all(p.item_image_links and p.price_amount for p in products)
    first = products[0]
    assert (first.item_name, first.price, first.price_amount, first.item_link) == KNOWN
    assert first.original_price_amount is None
    assert first.item_image_links[0].startswith(FILES)


def test_a_marked_down_card_gives_both_prices_and_a_plain_card_only_one() -> None:
    down, plain = _parse(
        _card("aa", "Scout Short", "<s>$ 98</s><span>$ 58</span>") + _card("bb", "Scout Short")
    )

    assert (down.price_amount, down.original_price_amount) == (Decimal("58"), Decimal("98"))
    assert (plain.price, plain.price_amount, plain.original_price_amount) == (
        "$48",
        Decimal("48"),
        None,
    )


def test_a_marked_button_is_a_size_in_stock() -> None:
    [product] = _parse(_card("aa", "Jean", sizes=_size("28") + _size("29", "true")))

    assert product.sizes == [
        {"label": "28", "in_stock": False},
        {"label": "29", "in_stock": True},
    ]


def test_a_card_with_no_marked_button_says_nothing_about_stock() -> None:
    [product] = _parse(_card("aa", "Jean", sizes=_size("28") + _size("29")))

    assert product.sizes == []


def test_a_gift_card_is_not_a_product() -> None:
    assert _parse(_card("physical-gift-card", "Gift Card")) == []


def _scrape(monkeypatch, slug: str, name: str) -> list[str]:
    """The tags from scrape() on one hand-made page, with the tags discovery reads from the address."""

    async def fake(self, page, url, page_tags, *args, **kwargs):
        return self.parse_html(BeautifulSoup(_card("aa", name), "html.parser"), page_tags)

    monkeypatch.setattr(CardScraper, "scrape", fake)
    tags = TagNormalizer().normalize(TagExtractor().extract(SITE + slug))
    [product] = asyncio.run(_scraper().scrape(None, SITE + slug, tags))
    assert product.categories == [{"url": SITE + slug, "tags": product.tags}]
    return sorted(product.tags)


@pytest.mark.parametrize(
    ("slug", "name", "expected"),
    [
        ("mens-all", "Pima Classic Tee", ["Mens", "T-Shirts"]),
        ("womens-all", "Pima Boxy Crew", ["T-Shirts", "Womens"]),
        ("mens-all", "Como Cashmere Crew", ["Mens", "Sweaters"]),
        ("womens-all", "Featherweight Terry Crewneck", ["Sweaters", "Womens"]),
        ("womens-all", "Surplus Rib L/S Crew", ["Tops", "Womens"]),
        ("mens-accessories", "Corgi Ribbed Cotton Dress Sock", ["Accessories", "Mens"]),
        ("mens-all", "Sno-Cap Shearling Rider Jacket", ["Mens", "Outerwear"]),
        ("womens-accessories", "Italian Leather Carry-All Tote", ["Bags", "Womens"]),
        ("mens-shoes", "Sanders X Buck Mason Officer Shoe", ["Mens", "Shoes"]),
        ("womens-all", "Mainstay Boxer Short", ["Underwear", "Womens"]),
        ("mens-all", "Paperback Twill Full Saddle Chino", ["Bottoms", "Mens"]),
        ("mens-all", "Big Oxford", ["Mens", "Tops"]),
        ("womens-tees", "Cap Sleeve Tee", ["T-Shirts", "Womens"]),
        # A name that states no type takes the page's.
        ("mens-pants", "Big Thing", ["Bottoms", "Mens"]),
    ],
)
def test_each_product_gets_the_group_and_type(monkeypatch, slug, name, expected) -> None:
    assert _scrape(monkeypatch, slug, name) == expected


def test_every_listed_page_gets_a_group_and_is_allowed_by_the_saved_robots_rules() -> None:
    """Discovery skips a listed page whose address gives no tag."""
    rules = Protego.parse((FIXTURES / "robots.txt").read_text(encoding="utf-8"))
    pages = _store()["category_allow_list"]

    assert pages
    assert len(pages) == len(set(pages))
    for url in pages:
        assert url.startswith(SITE)
        tags = TagNormalizer().normalize(TagExtractor().extract(url))
        assert {"Mens", "Womens"} & set(tags), url
        assert rules.can_fetch(url, "ClothingAggregatorBot"), url
    assert not rules.can_fetch(SITE + "mens-tees?page=2", "ClothingAggregatorBot")
