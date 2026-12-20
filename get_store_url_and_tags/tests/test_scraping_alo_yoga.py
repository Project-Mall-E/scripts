"""Alo Yoga: JSON-LD parsing of a category page and paging by the rel="next" link."""

import json
from decimal import Decimal
from pathlib import Path

from bs4 import BeautifulSoup

from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store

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
    assert scraper.next_page_url(_feed_page([_feed_item(1, ["10"])]), url) == (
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


def test_empty_feed_page_gives_no_products() -> None:
    scraper = get_scraper_for_store("AloYoga")
    assert scraper.parse_html(_feed_page([]), []) == []


def test_saved_feed_fixture_parses() -> None:
    scraper = get_scraper_for_store("AloYoga")
    html = (FIXTURE.parent / "bottoms-products-json.html").read_text(encoding="utf-8")
    products = scraper.parse_html(_soup(html), [])
    assert [p.item_name for p in products][0] == "Accolade Straight Leg Sweatpant - Black"
    assert len(products) == 3
