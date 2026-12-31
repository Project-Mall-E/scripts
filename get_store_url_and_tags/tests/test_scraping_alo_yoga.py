"""Alo Yoga: reading a category from the collection feed, and a saved category page."""

import json
import logging
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bs4 import BeautifulSoup

from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.utils.crawl_guard import CrawlGuard

FIXTURE = Path(__file__).parent / "fixtures" / "aloyoga" / "womens-leggings.html"


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def _page(products: list[dict], head: str = "") -> str:
    items = [{"@type": "ListItem", "item": {"@type": "Product", **p}} for p in products]
    data = {
        "@type": "CollectionPage",
        "mainEntity": {"@type": "ItemList", "itemListElement": items},
    }
    return f'<html><head>{head}<script type="application/ld+json">{json.dumps(data)}</script></head></html>'


def _product(i: int, **kw) -> dict:
    base = {
        "name": f"Legging {i}",
        "image": f"https://cdn.test/{i}.jpg",
        "offers": {
            "@type": "Offer",
            "price": 100 + i,
            "priceCurrency": "USD",
            "url": f"https://www.aloyoga.com/products/p{i}",
        },
    }
    base.update(kw)
    return base


def test_reads_every_product_with_all_fields_and_no_duplicates() -> None:
    scraper = get_scraper_for_store("AloYoga")
    products = scraper.parse_html(_soup(FIXTURE.read_text(encoding="utf-8")), ["Women", "Leggings"])
    assert len(products) == 15
    assert len({p.item_link for p in products}) == 15
    for p in products:
        assert p.item_name and p.item_link and p.price_amount and p.item_image_links
        assert p.currency == "USD"
        assert p.tags == ["Women", "Leggings"]


def test_each_product_keeps_its_own_price_and_image() -> None:
    scraper = get_scraper_for_store("AloYoga")
    products = scraper.parse_html(_soup(_page([_product(1), _product(2)])), [])
    assert [(p.item_name, p.price_amount, p.item_image_links) for p in products] == [
        ("Legging 1", Decimal(101), ["https://cdn.test/1.jpg"]),
        ("Legging 2", Decimal(102), ["https://cdn.test/2.jpg"]),
    ]


def test_product_without_price_or_link_is_not_complete() -> None:
    scraper = get_scraper_for_store("AloYoga")
    bad = _product(3, offers={"@type": "Offer"})
    products = scraper.parse_html(_soup(_page([_product(1), bad])), [])
    assert [p for p in scraper._drop_incomplete(products, "https://x.test")] == products[:1]


def _feed_page(products: list[dict]) -> BeautifulSoup:
    return _soup(f"<html><body><pre>{json.dumps({'products': products})}</pre></body></html>")


def _feed_item(i: int, prices: list[str]) -> dict:
    return {
        "title": f"Sweatpant {i}",
        "handle": f"sweatpant-{i}",
        "variants": [{"price": p} for p in prices],
        "images": [{"src": f"https://cdn.test/f{i}a.jpg"}, {"src": f"https://cdn.test/f{i}b.jpg"}],
    }


def test_page_one_asks_for_feed_page_two() -> None:
    scraper = get_scraper_for_store("AloYoga")
    soup = _soup(_page([_product(1)]))
    assert scraper.next_page_url(soup, "https://www.aloyoga.com/collections/leggings") == (
        "https://www.aloyoga.com/collections/leggings/products.json?limit=15&page=2"
    )


def test_feed_page_asks_for_the_next_feed_page() -> None:
    scraper = get_scraper_for_store("AloYoga")
    url = "https://www.aloyoga.com/collections/leggings/products.json?limit=15&page=4"
    assert scraper.next_page_url(_feed_page(_fixture_items(15)), url) == (
        "https://www.aloyoga.com/collections/leggings/products.json?limit=15&page=5"
    )


def test_feed_products_get_link_lowest_price_and_images() -> None:
    scraper = get_scraper_for_store("AloYoga")
    soup = _feed_page([_feed_item(1, ["148.00", "138.50"]), _feed_item(2, ["99.00"])])
    first, second = scraper.parse_html(soup, ["Women"])
    assert (first.item_name, first.item_link) == (
        "Sweatpant 1",
        "https://www.aloyoga.com/products/sweatpant-1",
    )
    assert (first.price, first.price_amount) == ("138.50 USD", Decimal("138.50"))
    assert first.item_image_links == ["https://cdn.test/f1a.jpg", "https://cdn.test/f1b.jpg"]
    assert (second.price, second.price_amount, second.tags) == ("99 USD", Decimal(99), ["Women"])


def test_discounted_feed_product_gets_the_old_price_of_its_cheapest_variant() -> None:
    item = _feed_item(1, [])
    item["variants"] = [
        {"price": "220.00", "compare_at_price": "310.00"},
        {"price": "208.00", "compare_at_price": "298.00"},
    ]
    [product] = get_scraper_for_store("AloYoga").parse_html(_feed_page([item]), [])
    assert (product.price, product.price_amount) == ("208 USD", Decimal(208))
    assert product.original_price_amount == Decimal(298)


@pytest.mark.parametrize("compare_at", [None, "", "0.00", "99.00", "80.00"])
def test_full_price_feed_product_gets_no_old_price(compare_at) -> None:
    item = _feed_item(1, [])
    item["variants"] = [{"price": "99.00", "compare_at_price": compare_at}]
    [product] = get_scraper_for_store("AloYoga").parse_html(_feed_page([item]), [])
    assert product.price_amount == Decimal(99)
    assert product.original_price_amount is None


def test_empty_feed_page_gives_no_products() -> None:
    scraper = get_scraper_for_store("AloYoga")
    assert scraper.parse_html(_feed_page([]), []) == []


def test_saved_feed_fixture_parses() -> None:
    scraper = get_scraper_for_store("AloYoga")
    html = (FIXTURE.parent / "bottoms-products-json.html").read_text(encoding="utf-8")
    products = scraper.parse_html(_soup(html), [])
    assert [p.item_name for p in products][0] == "Accolade Straight Leg Sweatpant - Black"
    assert len(products) == 3


def _fixture_items(count: int, start: int = 0) -> list[dict]:
    """`count` feed products modelled on the saved feed, each with its own handle and title."""
    html = (FIXTURE.parent / "bottoms-products-json.html").read_text(encoding="utf-8")
    saved = json.loads(_soup(html).find("pre").get_text())["products"]
    return [
        {**saved[i % len(saved)], "handle": f"item-{i}", "title": f"Item {i}"}
        for i in range(start, start + count)
    ]


CATEGORY = "https://www.aloyoga.com/collections/bottoms"


async def _scrape_category(tmp_path, feed_pages: list[str]):
    """Scrape one category: a full first feed page, then `feed_pages` in order."""
    first = _feed_html(_fixture_items(15))
    page = MagicMock()
    page.goto = AsyncMock(return_value=MagicMock(status=200))
    page.content = AsyncMock(side_effect=[first, *feed_pages])
    page.mouse.wheel = AsyncMock()
    scraper = get_scraper_for_store("AloYoga")
    guard = CrawlGuard(delay_min=0, delay_max=0)
    with patch("asyncio.sleep", new_callable=AsyncMock):
        products = await scraper.scrape(
            page, CATEGORY, [], max_pages=10, guard=guard, debug_dir=tmp_path
        )
    loaded = [call.args[0] for call in page.goto.await_args_list]
    return scraper, products, loaded, guard.counts["AloYoga"].fetched


def _feed_html(items: list[dict]) -> str:
    return str(_feed_page(items))


@pytest.mark.parametrize(
    ("feed_sizes", "total"),
    [((7,), 22), ((15, 7), 37), ((15, 0), 30), ((0,), 15)],
)
async def test_category_ends_at_the_last_page(tmp_path, caplog, feed_sizes, total) -> None:
    pages, start = [], 100
    for size in feed_sizes:
        pages.append(_feed_html(_fixture_items(size, start)))
        start += size
    with caplog.at_level(logging.WARNING):
        scraper, products, loaded, charged = await _scrape_category(tmp_path, pages)
    assert len(products) == total
    assert loaded == [
        f"{CATEGORY}/products.json?limit=15&page={n}" for n in range(1, 2 + len(feed_sizes))
    ]
    assert charged == len(loaded)  # no budget page without a page load
    assert scraper.suspected_blocks == 0
    assert list(tmp_path.iterdir()) == []
    assert caplog.records == []


async def test_first_page_is_read_from_the_feed_with_old_prices(tmp_path) -> None:
    item = _fixture_items(1, 500)[0]
    item["variants"] = [{"price": "208.00", "compare_at_price": "298.00"}]
    first = _feed_html([item])
    page = MagicMock()
    page.goto = AsyncMock(return_value=MagicMock(status=200))
    page.content = AsyncMock(return_value=first)
    page.mouse.wheel = AsyncMock()
    with patch("asyncio.sleep", new_callable=AsyncMock):
        [product] = await get_scraper_for_store("AloYoga").scrape(
            page, CATEGORY, [], max_pages=10, debug_dir=tmp_path
        )
    assert page.goto.await_args_list[0].args[0] == f"{CATEGORY}/products.json?limit=15&page=1"
    assert product.original_price_amount == Decimal(298)
    assert product.categories == [{"url": CATEGORY, "tags": []}]


async def test_full_page_with_a_dropped_product_is_not_the_last(tmp_path) -> None:
    full = _fixture_items(15, 100)
    del full[0]["handle"]  # the parser drops it; the feed still has 15
    pages = [_feed_html(full), _feed_html(_fixture_items(7, 200))]
    _, products, loaded, _ = await _scrape_category(tmp_path, pages)
    assert len(loaded) == 3
    assert len(products) == 15 + 14 + 7


@pytest.mark.parametrize(
    "answer",
    [
        "<html><body>x</body></html>",
        "<html><body><pre>not json</pre></body></html>",
        '<html><body><pre>{"errors": "x"}</pre></body></html>',
    ],
)
async def test_small_page_that_is_not_a_feed_is_a_suspected_block(tmp_path, answer) -> None:
    scraper, products, _, _ = await _scrape_category(tmp_path, [answer])
    assert len(products) == 15
    assert scraper.suspected_blocks == 1
    assert [p.name for p in tmp_path.iterdir()] == ["aloyoga-suspected-block.html"]
