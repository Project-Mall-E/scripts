"""Paging loop: stops on no new products and on max_pages; no duplicates; per-store hooks."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from get_store_url_and_tags.config import load_config
from get_store_url_and_tags.models import Product
from get_store_url_and_tags.scraping.base import BaseScraper
from get_store_url_and_tags.scraping.scrapers.abercrombie import AbercrombieScraper


def _product(n: int) -> Product:
    return Product(
        store="S",
        item_name=f"Item {n}",
        item_image_links=[],
        item_link=f"https://s.test/p/{n}",
        price="$1",
        tags=[],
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
        result = await PagedScraper().scrape(_page_for([[1], [2]]), "https://s.test/c?page=1", [])
    assert len(result) == 1


@pytest.mark.asyncio
async def test_no_paging_hook_means_one_page() -> None:
    class Plain(PagedScraper, register=False):
        def next_page_url(self, soup, current_url):
            return None

    with patch("asyncio.sleep", new_callable=AsyncMock):
        result = await Plain().scrape(
            _page_for([[1], [2]]), "https://s.test/c?page=1", [], max_pages=5
        )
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


@pytest.mark.asyncio
async def test_abercrombie_load_more_clicks_next_and_waits_for_new_cards() -> None:
    button = MagicMock()
    button.count = AsyncMock(return_value=1)
    button.is_disabled = AsyncMock(return_value=False)
    button.scroll_into_view_if_needed = AsyncMock()
    button.click = AsyncMock()
    card = MagicMock()
    card.get_attribute = AsyncMock(return_value="KIC_first")
    page = MagicMock()
    page.locator = lambda sel: MagicMock(first=button if "next page" in sel else card)
    page.wait_for_function = AsyncMock()
    assert await AbercrombieScraper().load_more(page) is True
    button.click.assert_awaited_once()
    assert page.wait_for_function.await_args.kwargs["arg"] == "KIC_first"


@pytest.mark.asyncio
async def test_abercrombie_load_more_stops_on_the_last_page() -> None:
    button = MagicMock()
    button.count = AsyncMock(return_value=1)
    button.is_disabled = AsyncMock(return_value=True)
    button.click = AsyncMock()
    page = MagicMock()
    page.locator = lambda sel: MagicMock(first=button)
    assert await AbercrombieScraper().load_more(page) is False
    button.click.assert_not_awaited()


def test_every_store_has_a_positive_max_pages() -> None:
    stores = {s.name: s.max_pages for s in load_config().stores}
    assert all(n >= 1 for n in stores.values())
    assert stores["AmericanEagle"] > 1 and stores["Abercrombie"] > 1


@pytest.mark.asyncio
async def test_every_read_of_the_page_waits_until_it_is_settled() -> None:
    steps: list[str] = []

    class Settling(BaseScraper, register=False):
        def parse_html(self, soup, tags):
            return [_product(int(n)) for n in soup.get_text().split()]

        async def load_more(self, page, scroll_delay_seconds=0.6):
            steps.append("more")
            return True

        async def wait_until_settled(self, page):
            steps.append("settle")

    bodies = iter(["1", "1 2"])

    async def content():
        steps.append("read")
        return f"<p>{next(bodies)}</p>"

    page = MagicMock(goto=AsyncMock(), content=content)
    page.mouse.wheel = AsyncMock()
    with patch("asyncio.sleep", new_callable=AsyncMock):
        result = await Settling(store_name="S").scrape(page, "https://s.test/c", [], max_pages=2)

    assert len(result) == 2
    assert steps == ["settle", "read", "more", "settle", "read"]
