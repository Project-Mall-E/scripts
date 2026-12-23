"""robots.txt Crawl-delay: read by the checker, used as a minimum by the guard and discovery."""

import logging
from unittest.mock import AsyncMock, MagicMock, patch

from get_store_url_and_tags.discovery.link_crawler import LinkCrawlerDiscovery
from get_store_url_and_tags.filters.robots_checker import RobotsChecker
from get_store_url_and_tags.models import StoreDefinition
from get_store_url_and_tags.scraping.orchestrator import ScrapingOrchestrator
from get_store_url_and_tags.utils.crawl_guard import CrawlGuard
from get_store_url_and_tags.utils.rate_limiter import RateLimiter

AGENT = "TestBot"


def _checker_with(text: str | None) -> RobotsChecker:
    """A checker whose robots.txt for example.com is `text` (None: no robots.txt)."""
    c = RobotsChecker(agent=AGENT)
    parser = None
    if text is not None:
        from urllib.robotparser import RobotFileParser

        parser = RobotFileParser()
        parser.parse(text.splitlines())
    c._parsers["example.com"] = parser
    return c


async def test_crawl_delay_for_our_agent():
    c = _checker_with("User-agent: TestBot\nCrawl-delay: 7\n\nUser-agent: *\nCrawl-delay: 2\n")
    assert await c.crawl_delay("https://example.com/x") == 7.0


async def test_crawl_delay_falls_back_to_star_group():
    c = _checker_with("User-agent: *\nCrawl-delay: 4\n")
    assert await c.crawl_delay("https://example.com/x") == 4.0


async def test_no_crawl_delay_in_file():
    c = _checker_with("User-agent: *\nDisallow: /admin\n")
    assert await c.crawl_delay("https://example.com/x") is None


async def test_crawl_delay_for_another_agent_only():
    c = _checker_with("User-agent: OtherBot\nCrawl-delay: 30\n")
    assert await c.crawl_delay("https://example.com/x") is None


async def test_no_robots_file_gives_none():
    assert await _checker_with(None).crawl_delay("https://example.com/x") is None


def test_guard_uses_larger_of_own_delay_and_crawl_delay():
    g = CrawlGuard(delay_min=2.0, delay_max=5.0)
    g.set_robots_delay("A", 10.0)
    assert g.delay_for("A") == (10.0, 10.0)
    g.set_robots_delay("B", 3.0)
    assert g.delay_for("B") == (3.0, 5.0)
    g.set_robots_delay("C", 1.0)
    assert g.delay_for("C") == (2.0, 5.0)
    assert g.delay_for("D") == (2.0, 5.0)  # no robots delay: unchanged


def test_guard_per_store_delay_and_slowdown_keep_the_floor():
    g = CrawlGuard(delays={"A": (1.0, 2.0)}, block_delay_factor=2.0)
    g.set_robots_delay("A", 6.0)
    assert g.delay_for("A") == (6.0, 6.0)
    g._slow_down("A")
    low, high = g.delay_for("A")
    assert low >= 6.0 and high >= 6.0


async def test_guard_wait_is_at_least_the_crawl_delay():
    g = CrawlGuard(delay_min=0.5, delay_max=1.0)
    g.set_robots_delay("A", 9.0)
    sleeps: list[float] = []

    async def fake_sleep(s):
        sleeps.append(s)

    with patch("get_store_url_and_tags.utils.crawl_guard.asyncio.sleep", fake_sleep):
        await g.before_page("A", "a.com")
        await g.before_page("A", "a.com")
    assert sleeps and sleeps[0] >= 8.9  # second load waits ~9s after the first


def test_guard_logs_robots_delay_once(caplog):
    g = CrawlGuard()
    with caplog.at_level(logging.INFO):
        g.set_robots_delay("A", 8.0)
        g.set_robots_delay("A", 8.0)
    assert sum("Crawl-delay" in r.message for r in caplog.records) == 1


async def test_rate_limiter_min_delay_wins():
    sleeps: list[float] = []

    async def fake_sleep(s):
        sleeps.append(s)

    r = RateLimiter(default_delay=1.0)
    with patch("get_store_url_and_tags.utils.rate_limiter.asyncio.sleep", fake_sleep):
        r._last_request_time["d.com"] = __import__("time").monotonic()
        await r.acquire("d.com", min_delay=6.0)
    assert sleeps and 5.0 < sleeps[0] <= 6.0


async def test_link_crawler_passes_crawl_delay_to_rate_limiter():
    store = StoreDefinition(
        name="S",
        homepage="https://example.com",
        domain="example.com",
        discovery_strategy="links",
        extra_category_patterns=[],
        extra_exclude_patterns=[],
        max_path_depth=None,
    )
    crawler = LinkCrawlerDiscovery(
        max_depth=0, robots_checker=_checker_with("User-agent: *\nCrawl-delay: 5\n")
    )
    page = MagicMock()
    page.goto = AsyncMock()
    page.title = AsyncMock(return_value="t")
    page.content = AsyncMock(return_value="<html></html>")
    page.query_selector_all = AsyncMock(return_value=[])
    page.evaluate = AsyncMock(return_value=[])
    pool_cm = MagicMock()
    pool_cm.__aenter__ = AsyncMock(return_value=page)
    pool_cm.__aexit__ = AsyncMock(return_value=None)
    acquire = AsyncMock()
    with (
        patch.object(crawler.pool, "page", return_value=pool_cm),
        patch.object(crawler.rate_limiter, "acquire", acquire),
        patch.object(crawler.robots_checker, "is_allowed", AsyncMock(return_value=True)),
    ):
        try:
            await crawler.discover(store)
        except Exception:  # page internals are mocked thinly; only the acquire call matters
            pass
    acquire.assert_awaited()
    assert acquire.await_args.kwargs["min_delay"] == 5.0


async def test_orchestrator_sets_guard_delay_from_robots():
    from get_store_url_and_tags.models import StoreLink

    checker = _checker_with("User-agent: *\nCrawl-delay: 12\n")
    guard = CrawlGuard(delay_min=2.0, delay_max=5.0)
    orch = ScrapingOrchestrator(guard=guard, robots_checker=checker)
    await orch._apply_robots_delay("S", [StoreLink(name="S", url="https://example.com/c", tags=[])])
    assert guard.delay_for("S") == (12.0, 12.0)
