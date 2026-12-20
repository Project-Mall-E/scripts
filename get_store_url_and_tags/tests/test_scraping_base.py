"""Tests for scraping.base."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bs4 import BeautifulSoup

from get_store_url_and_tags.models import Product
from get_store_url_and_tags.scraping.base import BaseScraper


class ConcreteScraper(BaseScraper):
    def parse_html(self, soup: BeautifulSoup, tags: list) -> list:
        return [
            Product(
                store=self.store_name,
                item_name="Test",
                item_image_links=[],
                item_link="https://example.com/1",
                price="$10",
                tags=tags,
            )
        ]


def test_base_scraper_content_ready_selector() -> None:
    s = BaseScraper(store_name="X")
    assert s.content_ready_selector() is None


def test_base_scraper_parse_html_not_implemented() -> None:
    s = BaseScraper(store_name="X")
    soup = BeautifulSoup("<html></html>", "html.parser")
    with pytest.raises(NotImplementedError):
        s.parse_html(soup, [])


@pytest.mark.asyncio
async def test_scrape_returns_products_from_parse_html() -> None:
    scraper = ConcreteScraper(store_name="TestStore")
    mock_page = MagicMock()
    mock_page.goto = AsyncMock()
    mock_page.content = AsyncMock(return_value="<html><body></body></html>")
    mock_page.mouse.wheel = AsyncMock()
    mock_page.wait_for_selector = AsyncMock()
    with patch("asyncio.sleep", new_callable=AsyncMock):
        result = await scraper.scrape(mock_page, "https://example.com", ["Tops"])
    assert len(result) == 1
    assert result[0].item_name == "Test"
    assert result[0].tags == ["Tops"]
    assert result[0].categories == [{"url": "https://example.com", "tags": ["Tops"]}]


@pytest.mark.asyncio
async def test_scrape_exception_returns_empty() -> None:
    scraper = ConcreteScraper(store_name="TestStore")
    mock_page = MagicMock()
    mock_page.goto = AsyncMock(side_effect=Exception("network error"))
    with patch("asyncio.sleep", new_callable=AsyncMock):
        result = await scraper.scrape(mock_page, "https://example.com", [])
    assert result == []


def _scrape_html(scraper: BaseScraper, html: str):
    mock_page = MagicMock()
    mock_page.goto = AsyncMock()
    mock_page.content = AsyncMock(return_value=html)
    mock_page.mouse.wheel = AsyncMock()
    return mock_page


AE_HTML = """
<div data-qa="product-card"><h3>Good Jean</h3><div data-qa="price">$40</div><a href="/p/good">x</a></div>
<div data-qa="product-card"><h3>No Link</h3><div data-qa="price">$41</div></div>
<div data-qa="product-card"><h3>No Price</h3><a href="/p/noprice">x</a></div>
"""

ABF_HTML = """
<ul>
<li data-testid="catalog-product-card"><h2>Good Top</h2><span data-testid="product-price">$30</span><a href="/shop/good">x</a></li>
<li data-testid="catalog-product-card"><h2>No Link</h2><span data-testid="product-price">$31</span></li>
<li data-testid="catalog-product-card"><h2>No Price</h2><a href="/shop/np">x</a></li>
</ul>
"""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scraper_path,html",
    [
        ("american_eagle.AmericanEagleScraper", AE_HTML),
        ("abercrombie.AbercrombieScraper", ABF_HTML),
    ],
)
async def test_scrape_drops_cards_without_link_or_price(scraper_path, html, caplog) -> None:
    import importlib

    mod, cls = scraper_path.split(".")
    scraper = getattr(
        importlib.import_module(f"get_store_url_and_tags.scraping.scrapers.{mod}"), cls
    )()
    with patch("asyncio.sleep", new_callable=AsyncMock):
        result = await scraper.scrape(_scrape_html(scraper, html), "https://x.test/c", [])
    assert [p.item_name for p in result] == [result[0].item_name]
    assert result[0].item_name.startswith("Good")
    assert result[0].item_link.startswith("https://")
    assert "None" not in (result[0].item_link, result[0].price)


def test_drop_incomplete_logs_counts_by_reason(caplog) -> None:
    s = BaseScraper("X")

    def mk(name, link, price):
        return Product("X", name, [], link, price, [])

    items = [
        mk("ok", "https://a.test/1", "$1"),
        mk("", "https://a.test/2", "$2"),
        mk("n", "https://a.test/3", None),
        mk("n", None, "$4"),
        mk("n", "/relative", "$5"),
        mk("n", "None", "$6"),
    ]
    with caplog.at_level("WARNING"):
        kept = s._drop_incomplete(items, "https://a.test/c")
    assert [p.item_link for p in kept] == ["https://a.test/1"]
    assert "5 incomplete" in caplog.text
    assert "1 no name" in caplog.text and "1 no price" in caplog.text and "3 no link" in caplog.text
