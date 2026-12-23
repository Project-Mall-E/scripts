"""Tests for the per-store proxy (proxy_env)."""

import json
import logging
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from get_store_url_and_tags.config import load_config
from get_store_url_and_tags.models import StoreLink
from get_store_url_and_tags.scraping.orchestrator import ScrapingOrchestrator
from get_store_url_and_tags.utils.browser import BrowserPool, ProxyConfigError, proxy_from_env

PROXY_URL = "http://user-x:pa%40ss-y@proxy-host.example:8080"


def _pool_with_context():
    browser = MagicMock()
    browser.is_connected = MagicMock(return_value=True)
    context = MagicMock()
    page = MagicMock()
    page.add_init_script = AsyncMock()
    context.new_page = AsyncMock(return_value=page)
    context.close = AsyncMock()
    browser.new_context = AsyncMock(return_value=context)
    pool = BrowserPool()
    pool._browsers = {True: browser}
    return pool, browser


def test_proxy_from_env_splits_server_and_login() -> None:
    proxy = proxy_from_env("P", {"P": PROXY_URL})
    assert proxy == {
        "server": "http://proxy-host.example:8080",
        "username": "user-x",
        "password": "pa@ss-y",
    }


def test_proxy_from_env_without_login_has_only_server() -> None:
    assert proxy_from_env("P", {"P": "http://h.example:3128"}) == {
        "server": "http://h.example:3128"
    }


def test_proxy_from_env_picks_one_url_of_a_pool() -> None:
    pool = "http://a.example:1,http://b.example:2"
    assert proxy_from_env("P", {"P": pool})["server"] in (
        "http://a.example:1",
        "http://b.example:2",
    )


@pytest.mark.parametrize("env", [{}, {"P": ""}, {"P": " , "}, {"P": "not-a-url"}])
def test_proxy_from_env_errors_name_the_variable_not_the_value(env) -> None:
    with pytest.raises(ProxyConfigError) as exc:
        proxy_from_env("P", env)
    assert "P" in str(exc.value)
    assert "not-a-url" not in str(exc.value)


@pytest.mark.asyncio
async def test_context_gets_the_proxy_from_the_variable(monkeypatch) -> None:
    monkeypatch.setenv("STORE_PROXY", PROXY_URL)
    pool, browser = _pool_with_context()
    async with pool.page(proxy_env="STORE_PROXY"):
        pass
    assert (
        browser.new_context.call_args.kwargs["proxy"]["server"] == "http://proxy-host.example:8080"
    )


@pytest.mark.asyncio
async def test_context_without_proxy_env_has_no_proxy() -> None:
    pool, browser = _pool_with_context()
    async with pool.page():
        pass
    assert "proxy" not in browser.new_context.call_args.kwargs


@pytest.mark.asyncio
async def test_missing_variable_does_not_fall_back_to_a_direct_context(monkeypatch) -> None:
    monkeypatch.delenv("STORE_PROXY", raising=False)
    pool, browser = _pool_with_context()
    with pytest.raises(ProxyConfigError):
        async with pool.page(proxy_env="STORE_PROXY"):
            pass
    browser.new_context.assert_not_called()


def test_config_reads_proxy_env_name_only(tmp_path) -> None:
    path = tmp_path / "c.json"
    path.write_text(
        json.dumps(
            {
                "stores": [
                    {
                        "name": "A",
                        "homepage": "https://a.example",
                        "domain": "a.example",
                        "proxy_env": "A_PROXY",
                    },
                    {"name": "B", "homepage": "https://b.example", "domain": "b.example"},
                ]
            }
        )
    )
    stores = {s.name: s for s in load_config(str(path)).stores}
    assert stores["A"].proxy_env == "A_PROXY"
    assert stores["B"].proxy_env is None


def _orchestrator(proxies, allowed):
    seen: dict = {}

    class FakePool:
        @asynccontextmanager
        async def page(self, proxy_env=None):
            seen["proxy_env"] = proxy_env
            yield MagicMock()

    robots = MagicMock()
    robots.is_allowed = AsyncMock(side_effect=lambda url: url in allowed)
    robots.crawl_delay = AsyncMock(return_value=None)
    scraper = MagicMock()
    scraper.scrape = AsyncMock(return_value=[])
    orch = ScrapingOrchestrator(pool=FakePool(), robots_checker=robots, proxies=proxies)
    orch.start_jitter_seconds = 0
    return orch, scraper, seen


@pytest.mark.asyncio
async def test_disallowed_url_is_not_fetched_through_a_proxy() -> None:
    orch, scraper, seen = _orchestrator({"S": "S_PROXY"}, allowed={"https://s.example/ok"})
    entries = [
        StoreLink(name="S", url="https://s.example/no", tags=[]),
        StoreLink(name="S", url="https://s.example/ok", tags=[]),
    ]
    with patch(
        "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store", return_value=scraper
    ):
        await orch.run(entries, sequential=True)
    fetched = [c.args[1] for c in scraper.scrape.call_args_list]
    assert fetched == ["https://s.example/ok"]
    assert seen["proxy_env"] == "S_PROXY"


@pytest.mark.asyncio
async def test_store_without_proxy_env_works_as_before() -> None:
    orch, scraper, seen = _orchestrator({}, allowed=set())  # robots would refuse everything
    entries = [StoreLink(name="S", url="https://s.example/any", tags=[])]
    with patch(
        "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store", return_value=scraper
    ):
        await orch.run(entries, sequential=True)
    assert [c.args[1] for c in scraper.scrape.call_args_list] == ["https://s.example/any"]
    assert seen["proxy_env"] is None
    orch.robots_checker.is_allowed.assert_not_called()


@pytest.mark.asyncio
async def test_log_names_the_store_but_not_the_proxy(monkeypatch, caplog) -> None:
    monkeypatch.setenv("S_PROXY", PROXY_URL)
    orch, scraper, _ = _orchestrator({"S": "S_PROXY"}, allowed={"https://s.example/ok"})
    entries = [StoreLink(name="S", url="https://s.example/ok", tags=[])]
    with caplog.at_level(logging.DEBUG):
        with patch(
            "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store",
            return_value=scraper,
        ):
            await orch.run(entries, sequential=True)
    text = caplog.text
    assert "[S] Using a proxy" in text
    for secret in ("proxy-host.example", "user-x", "pa@ss-y", "pa%40ss-y"):
        assert secret not in text
