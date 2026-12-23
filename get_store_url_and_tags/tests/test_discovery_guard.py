"""Discovery page loads go through the crawl guard."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from get_store_url_and_tags.discovery.link_crawler import LinkCrawlerDiscovery
from get_store_url_and_tags.discovery.navigation import NavigationDiscovery
from get_store_url_and_tags.models.store import StoreDefinition
from get_store_url_and_tags.summary import build_summaries
from get_store_url_and_tags.utils.crawl_guard import CrawlGuard, StoreStopped

STORE = StoreDefinition(name="S", homepage="https://www.s.test", domain="s.test")


def fast_guard(**kw) -> CrawlGuard:
    return CrawlGuard(delay_min=0, delay_max=0, backoff_seconds=(0.0,), **kw)


class FakePool:
    def __init__(self, page):
        self._page = page

    def page(self, **_kwargs):
        page = self._page

        class Ctx:
            async def __aenter__(self_inner):
                return page

            async def __aexit__(self_inner, *a):
                return False

        return Ctx()


def make_page(statuses=(200,), links=()):
    """A page whose goto answers with the given statuses in turn (the last one repeats)."""
    page = MagicMock()
    answers = list(statuses)
    urls = []

    async def goto(url, **kw):
        urls.append(url)
        status = answers.pop(0) if len(answers) > 1 else answers[0]
        return MagicMock(status=status)

    page.goto = goto
    page.urls = urls
    page.title = AsyncMock(return_value="Shop")
    page.content = AsyncMock(return_value="<html></html>")
    elements = []
    for href in links:
        el = MagicMock()
        el.get_attribute = AsyncMock(return_value=href)
        el.inner_text = AsyncMock(return_value="x")
        elements.append(el)
    page.query_selector_all = AsyncMock(return_value=elements)
    page.query_selector = AsyncMock(return_value=None)
    return page


def link_crawler(page, guard, **kw):
    robots = MagicMock()
    robots.is_allowed = AsyncMock(return_value=True)
    robots.crawl_delay = AsyncMock(return_value=None)
    return LinkCrawlerDiscovery(
        pool=FakePool(page), guard=guard, robots_checker=robots, post_goto_seconds=0, **kw
    )


@pytest.mark.asyncio
async def test_link_crawler_asks_guard_once_per_page_load():
    guard = fast_guard()
    page = make_page(links=["/a", "/b"])
    await link_crawler(page, guard, max_depth=1).discover(STORE)
    assert len(page.urls) == 3
    assert guard.counts["S"].discovery_fetched == 3
    assert guard.counts["S"].fetched == 0


@pytest.mark.asyncio
async def test_navigation_asks_guard_once():
    guard = fast_guard()
    page = make_page()
    nav = NavigationDiscovery(
        pool=FakePool(page),
        guard=guard,
        wait_for_nav=0,
        hover_delay_seconds=0,
        post_hover_seconds=0,
    )
    await nav.discover(STORE)
    assert guard.counts["S"].discovery_fetched == 1


@pytest.mark.asyncio
async def test_discovery_counts_in_the_daily_budget_shared_with_scraping():
    guard = fast_guard(default_budget=2)
    page = make_page(links=["/a", "/b", "/c"])
    await link_crawler(page, guard, max_depth=1).discover(STORE)
    assert len(page.urls) == 2  # third load refused: budget used
    assert "daily page budget" in guard.is_stopped("S")
    with pytest.raises(StoreStopped):
        await guard.before_page("S", "s.test")  # scraping sees the same budget


@pytest.mark.asyncio
async def test_block_in_discovery_backs_off_then_stops_like_scraping():
    guard = fast_guard(max_blocks_per_run=3)
    page = make_page(statuses=(403,))
    found = await link_crawler(page, guard, max_depth=1).discover(STORE)
    assert found == []
    assert guard.is_stopped("S") and "blocked" in guard.is_stopped("S")
    assert guard.counts["S"].blocks == 2  # one wait (30s list has one entry), then gave up
    assert len(page.urls) == 2


@pytest.mark.asyncio
async def test_block_then_good_page_retries_same_url():
    guard = fast_guard()
    page = make_page(statuses=(429, 200))
    await link_crawler(page, guard, max_depth=0).discover(STORE)
    assert page.urls == ["https://www.s.test", "https://www.s.test"]
    assert guard.counts["S"].blocks == 1
    assert guard.is_stopped("S") is None


@pytest.mark.asyncio
async def test_navigation_block_stops_store_and_returns_nothing():
    guard = fast_guard(max_blocks_per_run=1)
    page = make_page(statuses=(403,))
    nav = NavigationDiscovery(
        pool=FakePool(page),
        guard=guard,
        wait_for_nav=0,
        hover_delay_seconds=0,
        post_hover_seconds=0,
    )
    assert await nav.discover(STORE) == []
    assert guard.is_stopped("S")


@pytest.mark.asyncio
async def test_link_crawler_stops_at_store_page_limit():
    guard = fast_guard()
    page = make_page(links=[f"/c{i}" for i in range(20)])
    store = StoreDefinition(
        name="S", homepage="https://www.s.test", domain="s.test", link_crawler_max_pages=4
    )
    await link_crawler(page, guard, max_depth=1).discover(store)
    assert len(page.urls) == 4


def test_default_link_crawler_limit_is_15():
    assert STORE.link_crawler_max_pages == 15


def test_summary_has_discovery_pages_column():
    rows = build_summaries(
        ["S"],
        {},
        [],
        None,
        [],
        discovery_pages={"S": 7},
        stopped_reasons={"S": "blocked"},
        scraped=False,
    )
    assert rows[0].discovery_pages == 7 and rows[0].stopped_reason == "blocked"
