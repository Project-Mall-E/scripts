"""Tests for the saved discovery URL lists."""

import logging
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from get_store_url_and_tags.config import Config, Settings
from get_store_url_and_tags.discovery.cache import DiscoveryCache
from get_store_url_and_tags.models import DiscoveredURL
from get_store_url_and_tags.models.store import StoreDefinition
from get_store_url_and_tags.orchestrator import DiscoveryOrchestrator
from get_store_url_and_tags.summary import build_summaries, format_summary

HOME = "https://www.teststore.com"


def _store(strategy: str = "sitemap", **kw) -> StoreDefinition:
    return StoreDefinition(
        name="TestStore", homepage=HOME, domain="teststore.com", discovery_strategy=strategy, **kw
    )


def _urls(*paths: str, method: str = "sitemap") -> list[DiscoveredURL]:
    return [
        DiscoveredURL(
            url=f"{HOME}/{p}",
            store_name="TestStore",
            nav_text=p.title(),
            page_title=f"title {p}",
            breadcrumb_text=f"crumb {p}",
            discovery_method=method,
            depth=1,
        )
        for p in paths
    ]


def _orch(tmp_path, days: float = 7.0, refresh: bool = False, store=None):
    store = store or _store()
    config = Config(stores=[store], settings=Settings())
    cache = DiscoveryCache(tmp_path / "discovery_cache.json", days, refresh=refresh)
    orch = DiscoveryOrchestrator(config=config, cache=cache)
    orch._sitemap_discovery.discover = AsyncMock(return_value=_urls("new-a", "new-b"))
    return orch, store, cache


@pytest.mark.asyncio
async def test_first_run_discovers_and_saves(tmp_path):
    orch, store, cache = _orch(tmp_path)
    result = await orch._discover_store(store)
    assert [u.url for u in result] == [f"{HOME}/new-a", f"{HOME}/new-b"]
    orch._sitemap_discovery.discover.assert_awaited_once()
    assert "TestStore" not in orch.cached_stores
    # a new cache object reads the file: the list and the tag text were saved
    again = DiscoveryCache(tmp_path / "discovery_cache.json", 7.0).get("TestStore", HOME, "sitemap")
    assert again == result
    assert again[0].nav_text == "New-A" and again[0].breadcrumb_text == "crumb new-a"


@pytest.mark.asyncio
async def test_fresh_cache_skips_discovery(tmp_path):
    orch, store, cache = _orch(tmp_path)
    cache.put("TestStore", HOME, "sitemap", _urls("saved-1", "saved-2", "saved-3"))
    result = await orch._discover_store(store)
    assert [u.url for u in result] == [f"{HOME}/saved-{i}" for i in (1, 2, 3)]
    orch._sitemap_discovery.discover.assert_not_called()
    assert "TestStore" in orch.cached_stores
    assert orch.strategies_used["TestStore"] == "sitemap"


@pytest.mark.asyncio
async def test_old_cache_runs_discovery_and_replaces_it(tmp_path):
    orch, store, cache = _orch(tmp_path, days=7)
    cache.put(
        "TestStore", HOME, "sitemap", _urls("saved-1"), now=datetime.now(UTC) - timedelta(days=8)
    )
    result = await orch._discover_store(store)
    orch._sitemap_discovery.discover.assert_awaited_once()
    assert [u.url for u in result] == [f"{HOME}/new-a", f"{HOME}/new-b"]
    saved = cache.get("TestStore", HOME, "sitemap")
    assert [u.url for u in saved] == [f"{HOME}/new-a", f"{HOME}/new-b"]


@pytest.mark.asyncio
async def test_refresh_flag_ignores_fresh_cache(tmp_path):
    orch, store, cache = _orch(tmp_path, refresh=True)
    cache.put("TestStore", HOME, "sitemap", _urls("saved-1"))
    await orch._discover_store(store)
    orch._sitemap_discovery.discover.assert_awaited_once()
    assert "TestStore" not in orch.cached_stores


@pytest.mark.asyncio
async def test_zero_days_never_serves_cache(tmp_path):
    orch, store, cache = _orch(tmp_path, days=0)
    cache.put("TestStore", HOME, "sitemap", _urls("saved-1"))
    await orch._discover_store(store)
    orch._sitemap_discovery.discover.assert_awaited_once()


@pytest.mark.asyncio
async def test_zero_urls_keep_old_list_and_warn(tmp_path, caplog):
    orch, store, cache = _orch(tmp_path, days=7)
    cache.put(
        "TestStore", HOME, "sitemap", _urls("saved-1"), now=datetime.now(UTC) - timedelta(days=9)
    )
    orch._sitemap_discovery.discover = AsyncMock(return_value=[])
    with caplog.at_level(logging.WARNING):
        result = await orch._discover_store(store)
    assert result == []
    assert any("keeping the saved URL list" in r.getMessage() for r in caplog.records)
    # the old list is still in the file (found_at unchanged, so still old)
    reread = DiscoveryCache(tmp_path / "discovery_cache.json", 30.0)
    assert [u.url for u in reread.get("TestStore", HOME, "sitemap")] == [f"{HOME}/saved-1"]


@pytest.mark.asyncio
async def test_seed_urls_are_not_saved(tmp_path):
    store = _store(seed_urls=[f"{HOME}/seed"])
    orch, store, cache = _orch(tmp_path, store=store)
    orch._sitemap_discovery.discover = AsyncMock(return_value=[])
    result = await orch._discover_store(store)
    assert [u.discovery_method for u in result] == ["seed"]
    assert not cache.has_entry("TestStore")


def test_changed_homepage_or_strategy_misses(tmp_path):
    cache = DiscoveryCache(tmp_path / "c.json", 7.0)
    cache.put("TestStore", HOME, "sitemap", _urls("a"))
    assert cache.get("TestStore", HOME, "sitemap")
    assert cache.get("TestStore", "https://other.example", "sitemap") is None
    assert cache.get("TestStore", HOME, "auto") is None


def test_corrupt_file_is_ignored(tmp_path):
    path = tmp_path / "c.json"
    path.write_text("{not json", encoding="utf-8")
    cache = DiscoveryCache(path, 7.0)
    assert cache.get("TestStore", HOME, "sitemap") is None
    cache.put("TestStore", HOME, "sitemap", _urls("a"))
    assert DiscoveryCache(path, 7.0).get("TestStore", HOME, "sitemap")


def test_summary_marks_cached_store():
    rows = build_summaries(
        ["A", "B"], {}, [], None, parser_stores=["A", "B"], scraped=False, cached_stores={"A"}
    )
    assert [r.from_cache for r in rows] == [True, False]
    lines = format_summary(rows).splitlines()
    assert "Cached" in lines[1]
    assert " yes " in lines[2] and " no " in lines[3]
