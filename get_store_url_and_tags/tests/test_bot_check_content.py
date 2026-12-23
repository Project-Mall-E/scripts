"""A bot-check page served with HTTP 200 is a block in the scrape and product page stages."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from get_store_url_and_tags.models import Product, StoreLink
from get_store_url_and_tags.scraping.base import BaseScraper
from get_store_url_and_tags.scraping.orchestrator import ScrapingOrchestrator
from get_store_url_and_tags.scraping.pdp import PdpEnricher
from get_store_url_and_tags.summary import build_summaries
from get_store_url_and_tags.utils.crawl_guard import CrawlGuard, block_reason

DENIED_TITLE = "Access to this page has been denied."
SMALL_MARKER = (
    '<html><head><title>Shop</title></head><body><div id="px-captcha"></div></body></html>'
)
SMALL_TITLE = f"<html><head><title>{DENIED_TITLE}</title></head><body>x</body></html>"
BIG_WITH_SCRIPT = (
    "<html><head><title>New In</title><script src='https://c.test/px-captcha.js'></script></head>"
    "<body>" + "y" * 30000 + "</body></html>"
)


class _Grid(BaseScraper, register=False):
    def parse_html(self, soup, tags):
        return [
            Product(
                store=self.store_name,
                item_name="Tee",
                item_image_links=[],
                item_link="https://s.test/p/1",
                price="$1",
                tags=[],
            )
        ]


def _page(html: str) -> MagicMock:
    page = MagicMock()
    page.goto = AsyncMock(return_value=MagicMock(status=200))
    page.content = AsyncMock(return_value=html)
    page.mouse.wheel = AsyncMock()
    page.wait_for_selector = AsyncMock()
    return page


def _guard() -> CrawlGuard:
    return CrawlGuard(delay_min=0, delay_max=0, backoff_seconds=(7.0, 11.0))


def test_denied_title_is_a_block():
    assert "bot check" in block_reason(200, DENIED_TITLE)


@pytest.mark.parametrize("html", [SMALL_MARKER, SMALL_TITLE], ids=["marker", "title"])
async def test_small_bot_check_listing_backs_off_then_stops(html):
    guard = _guard()
    sleep = AsyncMock()
    with patch("asyncio.sleep", sleep):
        result = await _Grid(store_name="Loft").scrape(
            _page(html), "https://s.test/c", [], guard=guard
        )
    assert result == []
    assert [c.args[0] for c in sleep.await_args_list if c.args[0] in (7.0, 11.0)] == [7.0, 11.0]
    assert guard.counts["Loft"].blocks == 3 and guard.counts["Loft"].blocked
    assert guard.rest_reason("Loft", guard._state)  # rests before the next run


async def test_large_page_with_marker_in_a_script_is_not_a_block():
    guard = _guard()
    with patch("asyncio.sleep", AsyncMock()):
        result = await _Grid(store_name="Loft").scrape(
            _page(BIG_WITH_SCRIPT), "https://s.test/c", [], guard=guard
        )
    assert len(result) == 1 and guard.counts["Loft"].blocks == 0


async def test_size_limit_setting_decides_whether_the_body_is_read():
    guard = _guard()
    with patch("asyncio.sleep", AsyncMock()):
        await _Grid(store_name="Loft").scrape(
            _page(BIG_WITH_SCRIPT), "https://s.test/c", [], guard=guard, suspect_block_bytes=50_000
        )
    assert guard.counts["Loft"].blocked


async def test_store_without_parser_shows_blocked_in_the_summary(caplog):
    orch = ScrapingOrchestrator(pool=MagicMock(), guard=_guard())
    entries = [StoreLink(name="Loft", url=f"https://s.test/c{i}", tags=[]) for i in (1, 2, 3)]
    page = _page(SMALL_MARKER)
    with (
        patch("asyncio.sleep", AsyncMock()),
        patch(
            "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store",
            side_effect=lambda n: None,
        ),
    ):
        await orch._scrape_store_page(page, "Loft", entries)
    assert page.goto.await_count == 3  # first category and its two retries, nothing after the stop
    rows = build_summaries(
        ["Loft"], {"Loft": "sitemap"}, entries, orch.store_stats, parser_stores=[]
    )
    assert rows[0].status == "blocked"
    assert "no parser and no structured data" not in caplog.text


@pytest.mark.parametrize("html", [SMALL_MARKER, SMALL_TITLE], ids=["marker", "title"])
async def test_small_bot_check_product_page_stops_the_store(html):
    guard = _guard()
    enricher = PdpEnricher("Loft", guard, page_wait_seconds=0)
    product = Product(
        store="Loft",
        item_name="Tee",
        item_image_links=[],
        item_link="https://s.test/p/1",
        price="$1",
        tags=[],
    )
    with patch("asyncio.sleep", AsyncMock()):
        stats = await enricher.enrich(_page(html), [product])
    assert stats.fetched == 0 and guard.counts["Loft"].blocked
    assert product.pdp_fetched_at is None


async def test_large_product_page_with_marker_in_a_script_is_read():
    ld = '<script type="application/ld+json">{"@type": "Product", "name": "Tee"}</script>'
    guard = _guard()
    enricher = PdpEnricher("Loft", guard, page_wait_seconds=0)
    product = Product(
        store="Loft",
        item_name="Tee",
        item_image_links=[],
        item_link="https://s.test/p/1",
        price="$1",
        tags=[],
    )
    with patch("asyncio.sleep", AsyncMock()):
        stats = await enricher.enrich(
            _page(BIG_WITH_SCRIPT.replace("<body>", "<body>" + ld)), [product]
        )
    assert stats.fetched == 1 and guard.counts["Loft"].blocks == 0
