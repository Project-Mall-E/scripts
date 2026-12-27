"""Tests for scraping.scrapers.skims: grid cards only, names, prices, images, tags, store entry."""

import asyncio
import json
from decimal import Decimal
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from get_store_url_and_tags.scraping.card_scraper import CardScraper
from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.tagging import TagExtractor, TagNormalizer

STORES = Path(__file__).parent.parent / "config" / "stores.json"
IMAGE = "https://skims.imgix.net/s/files/1/files"


def _card(slug: str, line: str, title: str, price: str) -> str:
    return f"""
    <div data-testid="product-card">
      <a aria-label="View {title}" href="/products/{slug}">
        <img data-testid="media-image"
             src="{IMAGE}/{slug}.webp?v=12&amp;auto=format%2Ccompress&amp;w=400&amp;h=444&amp;fit=crop">
      </a>
      <p>Best Seller</p>
      <div><p>{line}</p><h3>{title}</h3></div>
      <div data-testid="product-card-price-row">{price}</div>
    </div>"""


def _parse(html: str):
    return get_scraper_for_store("Skims").parse_html(
        BeautifulSoup(html, "html.parser"), ["Womens", "Underwear"]
    )


def _grid(*cards: str) -> str:
    return f'<div class="grid grid-flow-row">{"".join(cards)}</div>'


def test_marked_down_card_has_the_current_and_the_original_price() -> None:
    price = '<span aria-label="Discounted from $44 to">$44</span><span>$26</span>'

    [product] = _parse(_grid(_card("brief", "FITS EVERYBODY", "brief", price)))

    assert product.item_name == "FITS EVERYBODY brief"
    assert product.price_amount == Decimal("26")
    assert product.original_price_amount == Decimal("44")


def test_card_with_one_price_has_no_original_price() -> None:
    [product] = _parse(_grid(_card("bra", "SKIMS ULTIMATE", "push-up bra", "<span>$64</span>")))

    assert product.item_name == "SKIMS ULTIMATE push-up bra"
    assert product.price_amount == Decimal("64")
    assert product.original_price_amount is None
    assert product.item_link == "https://skims.com/products/bra"


def test_image_is_the_whole_photo_at_phone_width() -> None:
    [product] = _parse(_grid(_card("thong", "COTTON", "thong", "<span>$18</span>")))

    assert product.item_image_links == [f"{IMAGE}/thong.webp?v=12&auto=format%2Ccompress&w=1080"]


def test_recommended_products_outside_the_grid_are_left_out() -> None:
    grid = _grid(_card("in-grid", "COTTON", "tank", "<span>$32</span>"))
    carousel = _card("recommended", "THE NORTH FACE", "jacket", "<span>$400</span>")

    products = _parse(f'{grid}<div class="swiper-slide">{carousel}</div>')

    assert [p.item_link for p in products] == ["https://skims.com/products/in-grid"]


@pytest.mark.parametrize(
    ("slug", "tags", "expected"),
    [
        ("thongs", ["Underwear"], ["Womens", "Underwear"]),
        ("mens-tanks", ["Mens", "Tops"], ["Mens", "Tops"]),
        ("kids-tees", ["Kids", "T-Shirts"], ["Kids", "T-Shirts"]),
        ("t-shirt-bras", ["Tops", "Underwear"], ["Womens", "Underwear"]),
        ("bikini-underwear", ["Swimwear", "Underwear"], ["Womens", "Underwear"]),
        ("boy-shorts", ["Shorts"], ["Womens", "Underwear"]),
    ],
)
def test_products_get_the_gender_and_the_right_type(
    monkeypatch, slug: str, tags: list[str], expected: list[str]
) -> None:
    seen: list[list[str]] = []

    async def fake_scrape(self, page, url, tags, *args, **kwargs):
        seen.append(tags)
        return []

    monkeypatch.setattr(CardScraper, "scrape", fake_scrape)
    url = f"https://skims.com/collections/{slug}"

    asyncio.run(get_scraper_for_store("Skims").scrape(None, url, tags))

    assert seen == [expected]


def _store() -> dict:
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    return next(s for s in stores if s["name"] == "Skims")


def test_every_listed_page_gets_a_clothing_type_tag() -> None:
    extractor, normalizer = TagExtractor(), TagNormalizer()
    types = set(extractor.rules["category"])
    listed = _store()["category_allow_list"]

    assert len(set(listed)) == len(listed)
    assert [
        u for u in listed if not types & set(normalizer.normalize(extractor.extract(url=u)))
    ] == []


def test_listed_pages_leave_out_sale_gift_and_accessory_pages() -> None:
    slugs = [u.rsplit("/", 1)[-1] for u in _store()["category_allow_list"]]
    left_out = ("sale", "gift", "accessor", "color", "best-sell", "new", "socks", "bags")

    assert [s for s in slugs if any(word in s for word in left_out)] == []
