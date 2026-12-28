"""Tests for scraping.scrapers.skims: grid cards, products from the API, names, prices, images, tags, store entry."""

import asyncio
import json
from decimal import Decimal
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from playwright.async_api import Error as PlaywrightError

from get_store_url_and_tags.scraping.card_scraper import CardScraper
from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store, skims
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


def _item(handle: str, title: str, price: str, before: str, **changes) -> dict:
    photos = [f"https://cdn.shopify.com/s/files/1/files/{handle}-{n}.webp?v=7" for n in "ab"]
    return {
        "handle": handle,
        "title": title,
        "availableForSale": True,
        "tags": ["category: TOPS", "FilterCollection: Cotton", "FilterCollection: Cotton Rib"],
        "priceRange": {"minVariantPrice": {"amount": price}},
        "compareAtPriceRange": {"minVariantPrice": {"amount": before}},
        "images": {"nodes": [{"url": url} for url in photos]},
    } | changes


def _feed(*items: dict) -> str:
    return (
        '<script type="application/json" data-scraper="category-products" data-after="">'
        f"{json.dumps(items)}</script>"
    )


def test_feed_product_reads_like_a_card() -> None:
    [product] = _parse(_feed(_item("tank-soot", "COTTON RIB TANK TOP | SOOT", "28.5", "48.0")))

    assert product.item_name == "COTTON RIB tank top"
    assert product.item_link == "https://skims.com/products/tank-soot"
    assert product.price == "$48 $28.50"
    assert product.price_amount == Decimal("28.5")
    assert product.original_price_amount == Decimal("48")
    assert product.currency == "USD"
    assert product.item_descriptions == ["cotton", "rib", "tank", "top"]
    assert product.item_image_links == [
        f"{IMAGE}/tank-soot-{n}.webp?v=7&auto=format%2Ccompress&w=1080" for n in "ba"
    ]


@pytest.mark.parametrize("before", ["54.0", "0.0"])
def test_feed_product_that_is_not_marked_down_has_no_original_price(before: str) -> None:
    [product] = _parse(_feed(_item("bra", "COTTON BRA | CLAY", "54.0", before)))

    assert (product.price, product.original_price_amount) == ("$54", None)


def test_feed_title_without_its_product_line_keeps_its_capitals() -> None:
    [product] = _parse(_feed(_item("w", "WAIST TRAINER | SAND", "68.0", "68.0")))

    assert product.item_name == "WAIST TRAINER"


def test_sold_out_feed_products_are_left_out() -> None:
    gone = _item("gone", "COTTON TEE | SNOW", "30.0", "30.0", availableForSale=False)

    products = _parse(_feed(gone, _item("here", "COTTON TEE | ONYX", "31.0", "31.0")))

    assert [p.item_link for p in products] == ["https://skims.com/products/here"]


def test_the_feed_is_read_instead_of_the_grid_that_is_still_on_the_page() -> None:
    grid = _grid(_card("in-grid", "COTTON", "tank", "<span>$32</span>"))

    products = _parse(grid + _feed(_item("in-feed", "COTTON TEE | ONYX", "31.0", "31.0")))

    assert [p.item_link for p in products] == ["https://skims.com/products/in-feed"]


class _FakePage:
    url = "https://skims.com/collections/bras"

    def __init__(self, result) -> None:
        self.result = result

    async def evaluate(self, script, arg):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.mark.parametrize(
    ("result", "more", "warned"),
    [
        ("ok", True, False),
        ("end", False, False),
        ("HTTP 429", False, True),
        (PlaywrightError("closed"), False, True),
    ],
)
def test_loading_more_stops_at_the_end_and_warns_on_a_failure(
    monkeypatch, result, more: bool, warned: bool
) -> None:
    warnings: list[tuple] = []
    monkeypatch.setattr(skims.logger, "warning", lambda *args: warnings.append(args))

    scraper = get_scraper_for_store("Skims")

    assert asyncio.run(scraper.load_more(_FakePage(result), 0)) is more
    assert bool(warnings) is warned


@pytest.mark.parametrize(
    ("slug", "tags", "expected"),
    [
        ("thongs", ["Underwear"], ["Underwear"]),
        ("mens-tanks", ["Mens", "Tops"], ["Mens", "Tops"]),
        ("kids-tees", ["Kids", "T-Shirts"], ["Kids", "T-Shirts"]),
        ("t-shirt-bras", ["Tops", "Underwear"], ["Underwear"]),
        ("bikini-underwear", ["Swimwear", "Underwear"], ["Underwear"]),
        ("boy-shorts", ["Shorts"], ["Underwear"]),
    ],
)
def test_pages_keep_their_gender_and_get_the_right_type(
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
    # "maternity-wear" holds every type: its products get them from their names.
    assert [
        u for u in listed if not types & set(normalizer.normalize(extractor.extract(url=u)))
    ] == ["https://skims.com/collections/maternity-wear"]


def test_listed_pages_leave_out_sale_gift_and_accessory_pages() -> None:
    slugs = [u.rsplit("/", 1)[-1] for u in _store()["category_allow_list"]]
    left_out = ("sale", "gift", "accessor", "color", "best-sell", "new", "socks", "bags")

    assert [s for s in slugs if any(word in s for word in left_out)] == []
