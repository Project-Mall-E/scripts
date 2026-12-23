"""Two runs at the same time share one crawl state and one discovery cache."""

import asyncio
import json
import multiprocessing
import os
import time
from unittest.mock import MagicMock

import pytest

from get_store_url_and_tags.discovery.cache import DiscoveryCache
from get_store_url_and_tags.models import DiscoveredURL
from get_store_url_and_tags.utils.crawl_guard import CrawlGuard, StoreStopped


def _guard(path, **kw) -> CrawlGuard:
    return CrawlGuard(state_path=path, delay_min=0, delay_max=0, backoff_seconds=(), **kw)


def _saved(path) -> dict:
    return json.loads(path.read_text())


async def test_two_guards_count_pages_against_one_budget(tmp_path):
    path = tmp_path / "state.json"
    first, second = (_guard(path, default_budget=10) for _ in range(2))
    for _ in range(5):
        await first.before_page("A", "a.com")
        await second.before_page("A", "a.com")
    for guard in (first, second):
        with pytest.raises(StoreStopped):
            await guard.before_page("A", "a.com")
    first.save_state()
    second.save_state()
    assert _saved(path)["pages_today"] == {"A": 10}


async def test_a_block_stays_after_the_other_guard_saves(tmp_path):
    path = tmp_path / "state.json"
    clean, blocked = _guard(path), _guard(path)
    await clean.before_page("A", "a.com")  # loaded before the block: must not clear it
    assert not await blocked.backoff("A", 0, "HTTP 403")
    assert _saved(path)["blocks"]["A"]["count"] == 1  # written when it happens
    clean.save_state()
    assert _saved(path)["blocks"]["A"]["count"] == 1


async def test_a_running_guard_honours_the_other_guards_block(tmp_path):
    path = tmp_path / "state.json"
    running, blocked = _guard(path), _guard(path)
    await running.before_page("A", "a.com")
    await blocked.backoff("A", 0, "HTTP 403")
    with pytest.raises(StoreStopped, match="resting after a block"):
        await running.before_page("A", "a.com")
    running.save_state()
    assert "A" in _saved(path)["blocks"]


async def test_apply_rest_sees_a_block_recorded_after_the_guard_started(tmp_path):
    path = tmp_path / "state.json"
    early, blocked = _guard(path), _guard(path)
    await blocked.backoff("A", 0, "HTTP 403")
    assert "resting after a block" in early.apply_rest("A")


async def test_a_guard_that_loaded_nothing_for_a_store_leaves_it_alone(tmp_path):
    path = tmp_path / "state.json"
    idle, busy = _guard(path), _guard(path)
    for _ in range(3):
        await busy.before_page("A", "a.com")
    busy.mark_fetched("https://a.com/p/1")
    busy.mark_category_fetched("https://a.com/c/2")
    busy.save_state()
    await busy.backoff("B", 0, "HTTP 429")
    before = _saved(path)
    await idle.before_page("Other", "o.com")
    idle.save_state()
    after = _saved(path)
    assert after["pages_today"] == {"A": 3, "Other": 1}
    for key in ("blocks", "fetched_at", "category_fetched_at"):
        assert after[key] == before[key]


async def test_forgotten_http_validators_are_not_brought_back(tmp_path):
    path = tmp_path / "state.json"
    first = _guard(path)
    first.remember_http("https://a.com/s.xml", {"ETag": "one"}, "body")
    first.save_state()
    second, third = _guard(path), _guard(path)
    second.remember_http("https://a.com/s.xml", {}, "body")
    second.save_state()
    third.save_state()
    assert _saved(path)["http"] == {}


async def test_a_failed_write_still_holds_the_budget_and_is_retried(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    guard = _guard(path, default_budget=2)

    def fail(*_):
        raise OSError("disk full")

    with monkeypatch.context() as patched:
        patched.setattr(os, "replace", fail)
        await guard.before_page("A", "a.com")
        await guard.before_page("A", "a.com")
        with pytest.raises(StoreStopped):
            await guard.before_page("A", "a.com")
    guard.save_state()
    assert _saved(path)["pages_today"] == {"A": 2}


async def test_a_crash_during_a_write_keeps_the_old_file(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    guard = _guard(path)
    await guard.before_page("A", "a.com")
    before = path.read_text()

    def crash(_):
        raise KeyboardInterrupt  # after the new text is written, before it replaces the file

    monkeypatch.setattr(os, "fsync", crash)
    with pytest.raises(KeyboardInterrupt):
        await guard.before_page("A", "a.com")
    assert path.read_text() == before
    assert not list(tmp_path.glob("*.tmp"))


async def test_fetch_marks_reach_the_file_only_when_the_run_saves(tmp_path):
    path = tmp_path / "state.json"
    guard = _guard(path)
    guard.mark_fetched("https://a.com/p/1")
    guard.mark_category_fetched("https://a.com/c/2")
    await guard.before_page("A", "a.com")  # writes the page count, mid-run
    await guard.backoff("B", 0, "HTTP 403")  # writes the block, mid-run
    assert _saved(path)["fetched_at"] == {} and _saved(path)["category_fetched_at"] == {}
    assert guard.recently_fetched("https://a.com/p/1")  # the run still knows its own marks
    guard.save_state()
    assert list(_saved(path)["fetched_at"]) == ["https://a.com/p/1"]
    assert list(_saved(path)["category_fetched_at"]) == ["https://a.com/c/2"]


def test_a_cache_entry_whose_write_failed_is_saved_with_the_next(tmp_path, monkeypatch):
    path = tmp_path / "discovery_cache.json"
    cache = DiscoveryCache(path, 7.0)

    def put(store):
        url = DiscoveredURL(
            url=f"https://{store}.com/new",
            store_name=store,
            nav_text=store,
            discovery_method="sitemap",
            depth=1,
        )
        cache.put(store, f"https://{store}.com", "sitemap", [url])

    with monkeypatch.context() as patched:
        patched.setattr(os, "replace", MagicMock(side_effect=OSError("disk full")))
        put("A")
    put("B")
    assert sorted(json.loads(path.read_text())["stores"]) == ["A", "B"]


async def test_yesterdays_count_does_not_stop_a_store_today(tmp_path):
    path = tmp_path / "state.json"
    guard = _guard(path, default_budget=1)
    await guard.before_page("A", "a.com")
    guard._state["day"] = "2000-01-01"  # as a run that has gone past midnight sees it
    path.write_text(json.dumps({**_saved(path), "day": "2000-01-01"}))
    await guard.before_page("A", "a.com")
    assert _saved(path)["pages_today"] == {"A": 1}


def test_two_caches_keep_both_stores(tmp_path):
    path = tmp_path / "discovery_cache.json"
    first, second = DiscoveryCache(path, 7.0), DiscoveryCache(path, 7.0)
    for cache, store in ((first, "A"), (second, "B")):
        url = DiscoveredURL(
            url=f"https://{store}.com/new",
            store_name=store,
            nav_text=store,
            discovery_method="sitemap",
            depth=1,
        )
        cache.put(store, f"https://{store}.com", "sitemap", [url])
    again = DiscoveryCache(path, 7.0)
    for store in ("A", "B"):
        saved = again.get(store, f"https://{store}.com", "sitemap")
        assert [u.url for u in saved] == [f"https://{store}.com/new"]


def _load_pages(path, start_at: float) -> None:
    async def run():
        guard = _guard(path, default_budget=None)
        await asyncio.sleep(max(0.0, start_at - time.time()))  # both processes start together
        for _ in range(100):
            await guard.before_page("A", "a.com")
        guard.save_state()

    asyncio.run(run())


def test_two_processes_add_their_page_counts(tmp_path):
    path = tmp_path / "state.json"
    context = multiprocessing.get_context("spawn")
    start_at = time.time() + 2
    processes = [context.Process(target=_load_pages, args=(path, start_at)) for _ in range(2)]
    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=60)
    assert [p.exitcode for p in processes] == [0, 0]
    assert _saved(path)["pages_today"] == {"A": 200}
