"""Store start jitter and concurrency settings."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from get_store_url_and_tags.config import Settings, load_config
from get_store_url_and_tags.models import StoreLink
from get_store_url_and_tags.scraping.orchestrator import ScrapingOrchestrator


def _config_file(tmp_path, settings: dict):
    path = tmp_path / "stores.json"
    path.write_text(json.dumps({"stores": [], "settings": settings}))
    return str(path)


def test_defaults_are_120_seconds_and_3_stores() -> None:
    s = Settings()
    assert (s.store_start_jitter_seconds, s.max_concurrent_stores) == (120.0, 3)


def test_shipped_config_has_both_settings() -> None:
    cfg = load_config()
    assert cfg.settings.max_concurrent_stores == 3
    assert cfg.settings.store_start_jitter_seconds == 120.0


def test_settings_are_read_from_config_file(tmp_path) -> None:
    cfg = load_config(
        _config_file(tmp_path, {"max_concurrent_stores": 2, "store_start_jitter_seconds": 7})
    )
    assert (cfg.settings.max_concurrent_stores, cfg.settings.store_start_jitter_seconds) == (2, 7)


@pytest.mark.parametrize("bad", [{"max_concurrent_stores": 0}, {"store_start_jitter_seconds": -1}])
def test_bad_values_are_rejected(tmp_path, bad) -> None:
    with pytest.raises(ValueError):
        load_config(_config_file(tmp_path, bad))


def test_scraping_semaphore_size_comes_from_settings() -> None:
    orch = ScrapingOrchestrator(settings=Settings(max_concurrent_stores=2), pool=MagicMock())
    assert orch.max_concurrent_stores == 2
    assert ScrapingOrchestrator(pool=MagicMock()).max_concurrent_stores == 3


def _scrape_orch(jitter: float, slots: int, waits: list[float], seen: dict):
    settings = SimpleNamespace(
        store_start_jitter_seconds=jitter, max_concurrent_stores=slots, fallback_probe_pages=2
    )
    orch = ScrapingOrchestrator(settings=settings, pool=MagicMock(), guard=MagicMock())
    orch.robots_checker = MagicMock()

    async def fake_sleep(seconds: float) -> None:
        waits.append(seconds)

    orch._sleep = fake_sleep
    return orch, seen


@pytest.mark.asyncio
async def test_scrape_waits_inside_range_for_each_store_in_parallel() -> None:
    waits: list[float] = []
    orch, _ = _scrape_orch(30.0, 3, waits, {})
    orch.guard.apply_rest.return_value = "rest"  # stop right after the wait
    orch.guard.save_state = MagicMock()
    entries = [StoreLink(name=f"S{i}", url=f"https://s{i}.com/c", tags=[]) for i in range(4)]
    await orch.run(entries)
    assert len(waits) == 4
    assert all(0.0 <= w <= 30.0 for w in waits)
    assert len(set(waits)) > 1


@pytest.mark.asyncio
async def test_scrape_of_one_store_does_not_wait() -> None:
    waits: list[float] = []
    orch, _ = _scrape_orch(30.0, 3, waits, {})
    orch.guard.apply_rest.return_value = "rest"
    orch.guard.save_state = MagicMock()
    entries = [StoreLink(name="Solo", url=f"https://solo.com/c{i}", tags=[]) for i in range(3)]
    await orch.run(entries)
    assert waits == []
    assert list(orch.store_stats) == ["Solo"]


@pytest.mark.asyncio
async def test_scrape_sequential_does_not_wait() -> None:
    waits: list[float] = []
    orch, _ = _scrape_orch(30.0, 3, waits, {})
    orch.guard.apply_rest.return_value = "rest"
    orch.guard.save_state = MagicMock()
    entries = [StoreLink(name=f"S{i}", url=f"https://s{i}.com/c", tags=[]) for i in range(3)]
    await orch.run(entries, sequential=True)
    assert waits == []


@pytest.mark.asyncio
async def test_scrape_runs_at_most_max_concurrent_stores() -> None:
    orch, _ = _scrape_orch(0.0, 2, [], {})
    orch.guard.save_state = MagicMock()
    running = peak = 0

    async def fake_page_scrape(page, store_name, store_entries):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        running -= 1
        return []

    class _Ctx:
        async def __aenter__(self):
            return MagicMock()

        async def __aexit__(self, *a):
            return False

    orch.guard.apply_rest.return_value = None
    orch.pool.page = lambda: _Ctx()
    orch._apply_robots_delay = lambda *a: asyncio.sleep(0)
    orch._scrape_store_page = fake_page_scrape
    entries = [StoreLink(name=f"S{i}", url=f"https://s{i}.com/c", tags=[]) for i in range(6)]
    await orch.run(entries)
    assert peak == 2
