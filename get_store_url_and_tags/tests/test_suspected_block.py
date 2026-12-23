"""A page with 0 products is logged with status, title and size; a small one counts as a suspected block."""

import logging
from unittest.mock import AsyncMock, MagicMock, patch

from bs4 import BeautifulSoup

from get_store_url_and_tags.scraping.base import BaseScraper
from get_store_url_and_tags.summary import ScrapeStats, build_summaries, format_summary


class _Empty(BaseScraper, register=False):
    def parse_html(self, soup: BeautifulSoup, tags: list[str]) -> list:
        return []


def _page(html: str, status: int = 200) -> MagicMock:
    page = MagicMock()
    page.goto = AsyncMock(return_value=MagicMock(status=status))
    page.content = AsyncMock(return_value=html)
    page.mouse.wheel = AsyncMock()
    page.wait_for_selector = AsyncMock()
    return page


SMALL = (
    "<html><head><title>Shell  Page</title><script>secret()</script></head><body>x</body></html>"
)
BIG = "<html><head><title>Real</title></head><body>" + "y" * 30000 + "</body></html>"


async def _scrape(scraper, html, tmp_path, url="https://s.test/c", status=200):
    with patch("asyncio.sleep", new_callable=AsyncMock):
        return await scraper.scrape(_page(html, status), url, [], debug_dir=tmp_path)


async def test_small_empty_page_is_counted_logged_and_saved_once(tmp_path, caplog):
    scraper = _Empty(store_name="Loft")
    with caplog.at_level(logging.WARNING):
        await _scrape(scraper, SMALL, tmp_path, "https://s.test/a", status=200)
        await _scrape(scraper, SMALL, tmp_path, "https://s.test/b", status=200)
    assert scraper.suspected_blocks == 2
    line = next(
        r.getMessage() for r in caplog.records if "0 products on https://s.test/a" in r.getMessage()
    )
    assert "HTTP status 200" in line and "'Shell Page'" in line and f"{len(SMALL)} bytes" in line
    saved = list(tmp_path.glob("*suspected-block.html"))
    assert [p.name for p in saved] == ["loft-suspected-block.html"]
    assert "secret()" not in saved[0].read_text()  # scripts removed


async def test_large_empty_page_is_not_counted(tmp_path, caplog):
    scraper = _Empty(store_name="Loft")
    with caplog.at_level(logging.WARNING):
        await _scrape(scraper, BIG, tmp_path)
    assert scraper.suspected_blocks == 0
    assert list(tmp_path.iterdir()) == []
    assert any(
        "0 products" in r.getMessage() and "suspected" not in r.getMessage() for r in caplog.records
    )


async def test_limit_is_a_setting(tmp_path):
    scraper = _Empty(store_name="Loft")
    with patch("asyncio.sleep", new_callable=AsyncMock):
        await scraper.scrape(
            _page(BIG), "https://s.test/c", [], debug_dir=tmp_path, suspect_block_bytes=50_000
        )
    assert scraper.suspected_blocks == 1


def test_summary_shows_suspected_blocks_per_store():
    from get_store_url_and_tags.models import StoreLink

    link = StoreLink(name="Loft", url="https://s.test/c", tags=[])
    rows = build_summaries(
        ["Loft"],
        {"Loft": "sitemap"},
        [link],
        {"Loft": ScrapeStats(urls_scraped=1, products=0, suspected_blocks=141)},
        parser_stores=["Loft"],
    )
    assert rows[0].suspected_blocks == 141
    text = format_summary(rows)
    assert "Suspect" in text and "141" in text
