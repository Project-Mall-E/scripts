"""Tests for scraping.structured: JSON-LD and embedded JSON."""

import json
from decimal import Decimal

from bs4 import BeautifulSoup

from get_store_url_and_tags.config import load_config
from get_store_url_and_tags.models import StoreLink
from get_store_url_and_tags.scraping.orchestrator import ScrapingOrchestrator
from get_store_url_and_tags.scraping.structured import (
    StructuredScraper,
    extract_embedded_json,
    extract_json_ld_products,
)


def page(*blocks: object, raw: list[str] | None = None) -> BeautifulSoup:
    scripts = [f'<script type="application/ld+json">{json.dumps(b)}</script>' for b in blocks] + [
        f'<script type="application/ld+json">{r}</script>' for r in raw or []
    ]
    return BeautifulSoup(f"<html><head>{''.join(scripts)}</head></html>", "html.parser")


def product(name="Tee", price="19.99", currency="USD", url="/p/tee", image="/img/tee.jpg"):
    return {
        "@type": "Product",
        "name": name,
        "url": url,
        "image": image,
        "offers": {"@type": "Offer", "price": price, "priceCurrency": currency},
    }


def test_single_product() -> None:
    [item] = extract_json_ld_products(page(product()), "https://s.com")
    assert item["name"] == "Tee"
    assert item["link"] == "https://s.com/p/tee"
    assert item["price"] == Decimal("19.99")
    assert item["currency"] == "USD"
    assert item["images"] == ["https://s.com/img/tee.jpg"]


def test_item_list_of_products() -> None:
    data = {
        "@type": "ItemList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "item": product("A", "10", "EUR", "/a")},
            {"@type": "ListItem", "position": 2, "item": product("B", "20", "GBP", "/b")},
        ],
    }
    items = extract_json_ld_products(page(data), "https://s.com")
    assert [(i["name"], i["price"], i["currency"]) for i in items] == [
        ("A", Decimal("10"), "EUR"),
        ("B", Decimal("20"), "GBP"),
    ]


def test_graph_and_type_list_and_offer_list() -> None:
    p = product("G")
    p["@type"] = ["Product", "Thing"]
    p["offers"] = [
        {"price": 30, "priceCurrency": "USD"},
        {"price": "25.50", "priceCurrency": "USD"},
    ]
    p["image"] = [{"url": "https://cdn.s.com/1.jpg"}, "https://cdn.s.com/1.jpg", "/2.jpg"]
    data = {"@graph": [{"@type": "WebSite"}, p]}
    [item] = extract_json_ld_products(page(data), "https://s.com")
    assert item["price"] == Decimal("25.50")
    assert item["images"] == ["https://cdn.s.com/1.jpg", "https://s.com/2.jpg"]


def test_item_list_of_urls_only_gives_nothing() -> None:
    data = {
        "@type": "ItemList",
        "itemListElement": [{"@type": "ListItem", "position": 1, "url": "https://s.com/a"}],
    }
    assert extract_json_ld_products(page(data), "https://s.com") == []


def test_invalid_json_is_skipped() -> None:
    soup = page(product("Ok"), raw=["{not json", ""])
    assert [i["name"] for i in extract_json_ld_products(soup, "https://s.com")] == ["Ok"]


def test_missing_price_gives_none() -> None:
    p = product()
    del p["offers"]
    [item] = extract_json_ld_products(page(p), "https://s.com")
    assert item["price"] is None


def test_extract_embedded_json() -> None:
    soup = BeautifulSoup(
        '<script id="__NEXT_DATA__" type="application/json">{"props": {"n": 1}}</script>'
        '<script id="bad">{oops</script>',
        "html.parser",
    )
    assert extract_embedded_json(soup, "__NEXT_DATA__") == {"props": {"n": 1}}
    assert extract_embedded_json(soup, "bad") is None
    assert extract_embedded_json(soup, "missing") is None


def test_scraper_builds_products_and_incomplete_are_dropped() -> None:
    scraper = StructuredScraper("S")
    scraper.base_url = "https://s.com"
    soup = page(product("Good", "5", "USD", "/good"), product("NoPrice", "", "USD", "/np"))
    products = scraper.parse_html(soup, ["tops"])
    kept = scraper._drop_incomplete(products, "https://s.com/c")
    assert [p.item_name for p in kept] == ["Good"]
    assert kept[0].price_amount == Decimal("5")
    assert kept[0].currency == "USD"
    assert kept[0].tags == ["tops"]
    assert kept[0].price == "5 USD"


class FakePage:
    def __init__(self, html: str):
        self.html = html
        self.mouse = self

    async def goto(self, *a, **k):
        pass

    async def wheel(self, *a):
        pass

    async def content(self):
        return self.html


def _html(*blocks) -> str:
    return str(page(*blocks))


async def _run(store: str, html: str, structured=()):
    orch = ScrapingOrchestrator(structured_stores=structured)
    entries = [StoreLink(name=store, url="https://nostore.example/c", tags=[])]
    return await orch._scrape_store_page(FakePage(html), store, entries)


async def test_unregistered_store_falls_back_to_json_ld(monkeypatch) -> None:
    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    result = await _run("Nope", _html(product("A", "9", "USD", "https://nostore.example/a")))
    assert [p.item_name for p in result] == ["A"]


async def test_unregistered_store_without_data_logs_and_returns_nothing(
    monkeypatch, caplog
) -> None:
    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    result = await _run("Nope", "<html></html>")
    assert result == []
    assert "no parser and no structured data" in caplog.text


async def test_structured_parser_config_overrides_registered_scraper(monkeypatch) -> None:
    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    html = _html(product("J", "7", "USD", "https://nostore.example/j"))
    result = await _run("AmericanEagle", html, structured=["AmericanEagle"])
    assert [p.item_name for p in result] == ["J"]


def test_config_reads_parser(tmp_path) -> None:
    path = tmp_path / "s.json"
    path.write_text(
        json.dumps(
            {
                "stores": [
                    {
                        "name": "A",
                        "homepage": "https://a.com",
                        "domain": "a.com",
                        "parser": "structured",
                    },
                    {"name": "B", "homepage": "https://b.com", "domain": "b.com"},
                ]
            }
        )
    )
    a, b = load_config(str(path)).stores
    assert (a.parser, b.parser) == ("structured", None)


async def _no_sleep(*a, **k):
    return None
