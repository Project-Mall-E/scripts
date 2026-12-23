"""Tests for utils.browser.BrowserPool, using a fake Playwright."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from get_store_url_and_tags.discovery.link_crawler import LinkCrawlerDiscovery
from get_store_url_and_tags.discovery.navigation import NavigationDiscovery
from get_store_url_and_tags.orchestrator import DiscoveryOrchestrator
from get_store_url_and_tags.utils.browser import (
    INIT_SCRIPT,
    BrowserPool,
    own_user_agent,
    version_mismatch,
)

from .test_orchestrator import _make_config


class FakeEnv:
    """Counts starts and tracks every context the pool opens."""

    def __init__(self) -> None:
        self.playwright_starts = 0
        self.launches = 0
        self.contexts: list[MagicMock] = []
        self.playwrights: list[MagicMock] = []
        self.browser = MagicMock()
        self.browser.version = "145.0.7632.6"
        self.browser.is_connected = MagicMock(return_value=True)
        self.browser.close = AsyncMock()
        self.browser.new_context = AsyncMock(side_effect=self._new_context)

    async def _new_context(self, **kwargs) -> MagicMock:
        ctx = MagicMock()
        ctx.kwargs = kwargs
        page = MagicMock()
        page.add_init_script = AsyncMock()
        ctx.page = page
        ctx.new_page = AsyncMock(return_value=page)
        ctx.close = AsyncMock()
        self.contexts.append(ctx)
        return ctx

    async def _launch(self, **kwargs) -> MagicMock:
        self.launches += 1
        await asyncio.sleep(0.01)  # let parallel callers overlap
        return self.browser

    def factory(self) -> MagicMock:
        outer = self

        async def start() -> MagicMock:
            outer.playwright_starts += 1
            await asyncio.sleep(0.01)
            pw = MagicMock()
            pw.chromium.launch = AsyncMock(side_effect=outer._launch)
            pw.stop = AsyncMock()
            outer.playwrights.append(pw)
            return pw

        starter = MagicMock()
        starter.start = start
        return starter


async def test_five_concurrent_pages_start_one_browser() -> None:
    env = FakeEnv()
    pool = BrowserPool(playwright_factory=env.factory)

    async def use() -> None:
        async with pool.page():
            await asyncio.sleep(0.01)

    await asyncio.gather(*[use() for _ in range(5)])
    assert env.playwright_starts == 1
    assert env.launches == 1
    assert len(env.contexts) == 5
    assert all(c.close.await_count == 1 for c in env.contexts)
    await pool.close()


async def test_exception_in_body_still_closes_context() -> None:
    env = FakeEnv()
    pool = BrowserPool(playwright_factory=env.factory)
    with pytest.raises(RuntimeError, match="boom"):
        async with pool.page():
            raise RuntimeError("boom")
    env.contexts[0].close.assert_awaited_once()
    await pool.close()


async def test_failure_while_preparing_page_still_closes_context() -> None:
    env = FakeEnv()
    pool = BrowserPool(playwright_factory=env.factory)

    async def new_context_with_bad_page(**kwargs):
        ctx = await FakeEnv._new_context(env, **kwargs)
        ctx.page.add_init_script = AsyncMock(side_effect=RuntimeError("init failed"))
        return ctx

    env.browser.new_context = AsyncMock(side_effect=new_context_with_bad_page)
    with pytest.raises(RuntimeError, match="init failed"):
        async with pool.page():
            pytest.fail("body must not run")
    env.contexts[0].close.assert_awaited_once()
    await pool.close()


async def test_page_has_user_agent_and_init_script(monkeypatch: pytest.MonkeyPatch) -> None:
    # A headed pool with no display starts Xvfb and passes `env`; fix the display so the
    # result does not depend on the machine.
    monkeypatch.setenv("DISPLAY", ":0")
    env = FakeEnv()
    pool = BrowserPool(headless=False, playwright_factory=env.factory)
    async with pool.page() as page:
        assert page is env.contexts[0].page
    ua = env.contexts[0].kwargs["user_agent"]
    assert "HeadlessChrome" not in ua
    assert "Chrome/145.0.0.0" in ua
    assert not version_mismatch(ua, env.browser.version)
    env.contexts[0].page.add_init_script.assert_awaited_once_with(INIT_SCRIPT)
    assert env.playwrights[0].chromium.launch.call_args.kwargs == {"headless": False}
    await pool.close()


async def test_close_stops_browser_and_playwright_and_allows_restart() -> None:
    env = FakeEnv()
    pool = BrowserPool(playwright_factory=env.factory)
    async with pool.page():
        pass
    await pool.close()
    env.browser.close.assert_awaited_once()
    env.playwrights[0].stop.assert_awaited_once()
    async with pool.page():
        pass
    assert env.playwright_starts == 2
    await pool.close()


async def test_close_without_start_is_a_noop() -> None:
    await BrowserPool().close()


async def test_failed_launch_stops_playwright_and_allows_retry() -> None:
    env = FakeEnv()
    pool = BrowserPool(playwright_factory=env.factory)

    async def bad_start():
        pw = MagicMock()
        pw.chromium.launch = AsyncMock(side_effect=RuntimeError("no chromium"))
        pw.stop = AsyncMock()
        env.playwrights.append(pw)
        return pw

    bad = MagicMock()
    bad.start = bad_start
    pool._playwright_factory = lambda: bad
    with pytest.raises(RuntimeError, match="no chromium"):
        async with pool.page():
            pass
    env.playwrights[0].stop.assert_awaited_once()
    pool._playwright_factory = env.factory
    async with pool.page():
        pass
    await pool.close()


async def test_disconnected_browser_is_replaced() -> None:
    env = FakeEnv()
    pool = BrowserPool(playwright_factory=env.factory)
    async with pool.page():
        pass
    env.browser.is_connected.return_value = False
    async with pool.page():
        pass
    assert env.playwright_starts == 2
    env.playwrights[0].stop.assert_awaited_once()
    await pool.close()


async def test_strategies_share_a_given_pool_and_do_not_close_it() -> None:
    pool = BrowserPool()
    pool.close = AsyncMock()  # type: ignore[method-assign]
    nav = NavigationDiscovery(pool=pool)
    crawler = LinkCrawlerDiscovery(pool=pool)
    assert nav.pool is pool and crawler.pool is pool
    await nav.close()
    await crawler.close()
    pool.close.assert_not_awaited()


async def test_strategy_closes_a_pool_it_created() -> None:
    nav = NavigationDiscovery()
    nav.pool.close = AsyncMock()  # type: ignore[method-assign]
    await nav.close()
    nav.pool.close.assert_awaited_once()


async def test_discovery_orchestrator_shares_one_pool() -> None:
    pool = BrowserPool()
    orch = DiscoveryOrchestrator(config=_make_config(), pool=pool)
    assert orch._nav_discovery.pool is pool
    assert orch._link_discovery.pool is pool


async def test_scraping_orchestrator_uses_settings_timeout_and_pool_page() -> None:
    from unittest.mock import patch

    from get_store_url_and_tags.config import Settings
    from get_store_url_and_tags.models import StoreLink
    from get_store_url_and_tags.scraping.orchestrator import ScrapingOrchestrator

    env = FakeEnv()
    pool = BrowserPool(playwright_factory=env.factory)
    scraper = MagicMock()
    scraper.scrape = AsyncMock(return_value=[])
    orch = ScrapingOrchestrator(pool=pool, settings=Settings(request_timeout_seconds=7.0))
    entries = [StoreLink(name="S", url="https://s.com/c", tags=[])]
    with patch(
        "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store",
        return_value=scraper,
    ):
        await orch.run(entries, sequential=True)
    assert scraper.scrape.call_args.kwargs["timeout_ms"] == 7000.0
    assert env.contexts[0].close.await_count == 1
    assert env.playwright_starts == 1
    await orch.pool.close()


async def test_scraping_orchestrator_closes_context_when_scrape_fails() -> None:
    from unittest.mock import patch

    from get_store_url_and_tags.models import StoreLink
    from get_store_url_and_tags.scraping.orchestrator import ScrapingOrchestrator

    env = FakeEnv()
    pool = BrowserPool(playwright_factory=env.factory)
    scraper = MagicMock()
    scraper.scrape = AsyncMock(side_effect=RuntimeError("blocked"))
    orch = ScrapingOrchestrator(pool=pool)
    entries = [StoreLink(name="S", url="https://s.com/c", tags=[])]
    with patch(
        "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store",
        return_value=scraper,
    ):
        await orch.run(entries, sequential=False)
    env.contexts[0].close.assert_awaited_once()
    await pool.close()


async def test_base_scraper_timeouts_come_from_argument() -> None:
    from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store

    scraper = get_scraper_for_store("Abercrombie")
    assert scraper is not None
    page = MagicMock()
    page.goto = AsyncMock()
    page.wait_for_selector = AsyncMock()
    page.mouse.wheel = AsyncMock()
    page.content = AsyncMock(return_value="<html></html>")
    await scraper.scrape(
        page, "https://x.test/c", [], page_wait_seconds=0, scroll_delay_seconds=0, timeout_ms=9000
    )
    assert page.goto.call_args.kwargs["timeout"] == 9000
    if page.wait_for_selector.await_count:
        assert page.wait_for_selector.call_args.kwargs["timeout"] == 4500


async def test_configured_user_agent_with_other_major_is_flagged(caplog) -> None:
    env = FakeEnv()
    old = "Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/122.0.0.0 Safari/537.36"
    assert version_mismatch(old, env.browser.version)
    pool = BrowserPool(playwright_factory=env.factory, user_agent=old)
    async with pool.page():
        pass
    assert env.contexts[0].kwargs["user_agent"] == old
    assert "names Chrome 122" in caplog.text
    await pool.close()


def test_own_user_agent_per_platform() -> None:
    assert own_user_agent("145.0.7632.6", "win32") == (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
    )
    assert "X11; Linux x86_64" in own_user_agent("145.0.7632.6", "linux")
    assert "Macintosh" in own_user_agent("145.0.7632.6", "darwin")


async def test_channel_is_passed_to_launch() -> None:
    env = FakeEnv()
    pool = BrowserPool(playwright_factory=env.factory, channel="chrome")
    async with pool.page():
        pass
    assert env.playwrights[0].chromium.launch.call_args.kwargs["channel"] == "chrome"
    await pool.close()


async def test_default_settings_user_agent_matches_real_chromium() -> None:
    """Real bundled Chromium: the default identity names the same major as the browser."""
    from get_store_url_and_tags.config import Settings

    pool = BrowserPool(user_agent=Settings().user_agent)
    try:
        async with pool.page() as page:
            ua = await page.evaluate("navigator.userAgent")
            version = pool._browsers[True].version
    except Exception as exc:  # no browser installed on this machine
        pytest.skip(f"Chromium not available: {exc}")
    finally:
        await pool.close()
    assert "HeadlessChrome" not in ua
    assert not version_mismatch(ua, version), (ua, version)


def _saving_env(tmp_path):
    """FakeEnv whose contexts return a distinct state from storage_state()."""
    env = FakeEnv()
    original = env._new_context

    async def new_context(**kwargs):
        ctx = await original(**kwargs)
        ctx.storage_state = AsyncMock(return_value={"cookies": [{"name": "c", "value": "v1"}]})
        return ctx

    env.browser.new_context = AsyncMock(side_effect=new_context)
    return env


async def test_kept_session_is_saved_then_loaded_next_time(tmp_path) -> None:
    env = _saving_env(tmp_path)
    pool = BrowserPool(playwright_factory=env.factory, session_dir=tmp_path / "s")
    async with pool.page(store="Shop A", keep_session=True):
        pass
    saved = list((tmp_path / "s").glob("*.json"))
    assert [p.name for p in saved] == ["Shop_A.json"]
    assert "storage_state" not in env.contexts[0].kwargs  # nothing saved yet
    assert oct(saved[0].stat().st_mode & 0o777) == "0o600"
    async with pool.page(store="Shop A", keep_session=True):
        pass
    assert env.contexts[1].kwargs["storage_state"] == str(saved[0])
    async with pool.page(store="Shop B", keep_session=True):
        pass
    assert "storage_state" not in env.contexts[2].kwargs  # each store has its own file


async def test_fresh_session_loads_nothing_but_still_saves(tmp_path) -> None:
    env = _saving_env(tmp_path)
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "Shop.json").write_text('{"cookies": [], "old": true}')
    pool = BrowserPool(
        playwright_factory=env.factory, session_dir=tmp_path / "s", fresh_session=True
    )
    async with pool.page(store="Shop", keep_session=True):
        pass
    assert "storage_state" not in env.contexts[0].kwargs
    assert "v1" in (tmp_path / "s" / "Shop.json").read_text()  # replaced by this run's cookies


async def test_session_off_by_default_writes_nothing(tmp_path) -> None:
    env = _saving_env(tmp_path)
    pool = BrowserPool(playwright_factory=env.factory, session_dir=tmp_path / "s")
    async with pool.page(store="Shop"):  # keep_session not set
        pass
    async with pool.page(keep_session=True):  # no store name
        pass
    assert not (tmp_path / "s").exists()
    assert all("storage_state" not in c.kwargs for c in env.contexts)


async def test_save_failure_does_not_log_cookie_values(tmp_path, caplog) -> None:
    env = _saving_env(tmp_path)

    async def new_context(**kwargs):
        ctx = await FakeEnv._new_context(env, **kwargs)
        ctx.storage_state = AsyncMock(side_effect=RuntimeError("secret-cookie-value"))
        return ctx

    env.browser.new_context = AsyncMock(side_effect=new_context)
    pool = BrowserPool(playwright_factory=env.factory, session_dir=tmp_path / "s")
    async with pool.page(store="Shop", keep_session=True):
        pass
    assert "secret-cookie-value" not in caplog.text
    assert env.contexts[0].close.await_count == 1  # the context still closed


async def test_unreadable_saved_state_starts_fresh(tmp_path) -> None:
    env = _saving_env(tmp_path)
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "Shop.json").write_text("not json")
    first = env.browser.new_context.side_effect

    async def flaky(**kwargs):
        if "storage_state" in kwargs:
            raise ValueError("bad state")
        return await first(**kwargs)

    env.browser.new_context = AsyncMock(side_effect=flaky)
    pool = BrowserPool(playwright_factory=env.factory, session_dir=tmp_path / "s")
    async with pool.page(store="Shop", keep_session=True):
        pass
    assert len(env.contexts) == 1
    assert "storage_state" not in env.contexts[0].kwargs
