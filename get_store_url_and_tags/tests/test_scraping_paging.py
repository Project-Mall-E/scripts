"""Paging loop: stops on no new products and on max_pages; no duplicates; per-store hooks."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bs4 import BeautifulSoup

from get_store_url_and_tags.config import load_config
from get_store_url_and_tags.models import Product
from get_store_url_and_tags.scraping.base import BaseScraper
from get_store_url_and_tags.scraping.scrapers.abercrombie import AbercrombieScraper


def _product(n: int) -> Product:
    return Product(
        store="S", item_name=f"Item {n}", item_image_links=[],
        item_link=f"https://s.test/p/{n}", price="$1", tags=[],
    )


class PagedScraper(BaseScraper, register=False):
    """Page N of the fake site holds the product numbers in PAGES[N-1]."""

    PAGES: list[list[int]] = []

    def __init__(self):
        super().__init__(store_name="S")

    def parse_html(self, soup, tags):
        return [_product(int(n)) for n in soup.get_text().split()]

    def next_page_url(self, soup, current_url):
        n = int(current_url.rsplit("=", 1)[-1]) + 1
        return f"https://s.test/c?page={n}"


def _page_for(pages: list[list[int]]) -> MagicMock:
    page = MagicMock()
    page.mouse.wheel = AsyncMock()
    state = {"url": None}

    async def goto(url, **kw):
        state["url"] = url

    async def content():
        n = int(state["url"].rsplit("=", 1)[-1])
        body = " ".join(str(x) for x in pages[n - 1]) if n <= len(pages) else ""
        return f"<html><body>{body}</body></html>"

    page.goto = goto
    page.content = content
    return page


async def _run(pages, max_pages):
    with patch("asyncio.sleep", new_callable=AsyncMock):
        return await PagedScraper().scrape(
            _page_for(pages), "https://s.test/c?page=1", [], max_pages=max_pages
        )


@pytest.mark.asyncio
async def test_follows_pages_until_one_adds_nothing_new() -> None:
    result = await _run([[1, 2], [3, 4], [3, 4]], max_pages=10)
    assert [p.item_name for p in result] == ["Item 1", "Item 2", "Item 3", "Item 4"]


@pytest.mark.asyncio
async def test_stops_at_max_pages() -> None:
    result = await _run([[1], [2], [3], [4]], max_pages=2)
    assert len(result) == 2


@pytest.mark.asyncio
async def test_product_on_two_pages_is_kept_once() -> None:
    result = await _run([[1, 2], [2, 3]], max_pages=5)
    assert [p.item_link for p in result] == [f"https://s.test/p/{n}" for n in (1, 2, 3)]


@pytest.mark.asyncio
async def test_default_reads_one_page() -> None:
    with patch("asyncio.sleep", new_callable=AsyncMock):
        result = await PagedScraper().scrape(
            _page_for([[1], [2]]), "https://s.test/c?page=1", []
        )
    assert len(result) == 1


@pytest.mark.asyncio
async def test_no_paging_hook_means_one_page() -> None:
    class Plain(PagedScraper, register=False):
        def next_page_url(self, soup, current_url):
            return None

    with patch("asyncio.sleep", new_callable=AsyncMock):
        result = await Plain().scrape(_page_for([[1], [2]]), "https://s.test/c?page=1", [], max_pages=5)
    assert len(result) == 1


@pytest.mark.asyncio
async def test_load_more_grows_the_same_page() -> None:
    class Scrolling(BaseScraper, register=False):
        calls = 0

        def parse_html(self, soup, tags):
            return [_product(int(n)) for n in soup.get_text().split()]

        async def load_more(self, page, scroll_delay_seconds=0.6):
            self.calls += 1
            return True

    page = MagicMock()
    page.goto = AsyncMock()
    page.mouse.wheel = AsyncMock()
    bodies = iter(["1 2", "1 2 3 4", "1 2 3 4"])
    page.content = AsyncMock(side_effect=lambda: f"<p>{next(bodies)}</p>")
    scraper = Scrolling(store_name="S")
    with patch("asyncio.sleep", new_callable=AsyncMock):
        result = await scraper.scrape(page, "https://s.test/c", [], max_pages=9)
    assert [p.item_name for p in result] == ["Item 1", "Item 2", "Item 3", "Item 4"]
    assert scraper.calls == 2  # second load_more added nothing, loop stopped


def test_abercrombie_next_page_url_steps_the_offset() -> None:
    s = AbercrombieScraper()
    soup = BeautifulSoup("", "html.parser")
    first = s.next_page_url(soup, "https://www.abercrombie.com/shop/us/mens-tops")
    assert "start=90" in first and "rows=90" in first
    assert "start=180" in s.next_page_url(soup, first)


def test_every_store_has_a_positive_max_pages() -> None:
    stores = {s.name: s.max_pages for s in load_config().stores}
    assert all(n >= 1 for n in stores.values())
    assert stores["AmericanEagle"] > 1 and stores["Abercrombie"] > 1
