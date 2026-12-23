"""Tests for stores that need a headed browser (`"headless": false`) and the Xvfb fallback."""

import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from get_store_url_and_tags.config import load_config
from get_store_url_and_tags.scraping.orchestrator import ScrapingOrchestrator
from get_store_url_and_tags.utils import browser as browser_mod
from get_store_url_and_tags.utils.browser import BrowserPool, DisplayError

from .test_utils_browser import FakeEnv


def _launches(env: FakeEnv) -> list[dict]:
    return [c.kwargs for pw in env.playwrights for c in pw.chromium.launch.call_args_list]


async def test_headed_page_uses_second_browser_in_headless_pool() -> None:
    env = FakeEnv()
    pool = BrowserPool(headless=True, playwright_factory=env.factory)
    with patch.dict(os.environ, {"DISPLAY": ":0"}):
        async with pool.page():
            pass
        async with pool.page(headless=False):
            pass
        async with pool.page(headless=False):
            pass
    assert env.playwright_starts == 1
    assert [k["headless"] for k in _launches(env)] == [True, False]
    await pool.close()


async def test_headed_with_display_does_not_start_xvfb() -> None:
    env = FakeEnv()
    starter = AsyncMock()
    pool = BrowserPool(playwright_factory=env.factory, xvfb_starter=starter)
    with patch.dict(os.environ, {"DISPLAY": ":7"}):
        async with pool.page(headless=False):
            pass
    starter.assert_not_called()
    assert "env" not in _launches(env)[0]
    await pool.close()


async def test_headed_without_display_starts_xvfb_and_stops_it() -> None:
    env = FakeEnv()
    proc = MagicMock(returncode=None)
    proc.wait = AsyncMock()
    starter = AsyncMock(return_value=(proc, ":42"))
    pool = BrowserPool(playwright_factory=env.factory, xvfb_starter=starter)
    clean = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
    with (
        patch.object(browser_mod.sys, "platform", "linux"),
        patch.dict(os.environ, clean, clear=True),
    ):
        async with pool.page(headless=False):
            pass
        async with pool.page(headless=False):
            pass
    starter.assert_awaited_once()
    assert _launches(env)[0]["env"]["DISPLAY"] == ":42"
    await pool.close()
    proc.terminate.assert_called_once()


async def test_headless_page_never_starts_xvfb() -> None:
    env = FakeEnv()
    starter = AsyncMock()
    pool = BrowserPool(playwright_factory=env.factory, xvfb_starter=starter)
    clean = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
    with patch.dict(os.environ, clean, clear=True):
        async with pool.page():
            pass
    starter.assert_not_called()
    await pool.close()


async def test_missing_xvfb_raises_clear_error() -> None:
    with patch.object(browser_mod.shutil, "which", return_value=None):
        with pytest.raises(DisplayError, match="Xvfb is not installed"):
            await browser_mod.start_xvfb()


async def test_xvfb_failure_leaves_pool_usable_for_headless() -> None:
    env = FakeEnv()
    starter = AsyncMock(side_effect=DisplayError("no xvfb"))
    pool = BrowserPool(playwright_factory=env.factory, xvfb_starter=starter)
    clean = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
    with patch.dict(os.environ, clean, clear=True):
        with pytest.raises(DisplayError):
            async with pool.page(headless=False):
                pass
        async with pool.page(headless=True):
            pass
    await pool.close()


@pytest.mark.skipif(not browser_mod.shutil.which("Xvfb"), reason="Xvfb not installed")
async def test_real_xvfb_reports_a_display_and_stops() -> None:
    proc, display = await browser_mod.start_xvfb()
    try:
        assert display.startswith(":") and display[1:].isdigit()
        assert proc.returncode is None
    finally:
        proc.terminate()
        await proc.wait()


def _orch(pool: MagicMock, headed: set[str]) -> ScrapingOrchestrator:
    return ScrapingOrchestrator(headless=True, pool=pool, headed_stores=headed)


async def test_only_the_headed_store_asks_for_a_headed_page() -> None:
    pool = MagicMock()
    asked: dict[str, dict] = {}

    def page(**kwargs):
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=MagicMock())
        cm.__aexit__ = AsyncMock(return_value=False)
        asked[len(asked) and "b" or "a"] = kwargs
        return cm

    pool.page = MagicMock(side_effect=page)
    orch = _orch(pool, {"Headed"})
    orch._scrape_store_page = AsyncMock(return_value=[])
    sem = __import__("asyncio").Semaphore(1)
    await orch._scrape_one_store("Plain", [], sem)
    await orch._scrape_one_store("Headed", [], sem)
    assert asked["a"] == {}
    assert asked["b"] == {"headless": False}


async def test_display_error_skips_store_with_reason() -> None:
    pool = MagicMock()
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(side_effect=DisplayError("Xvfb is not installed"))
    cm.__aexit__ = AsyncMock(return_value=False)
    pool.page = MagicMock(return_value=cm)
    orch = _orch(pool, {"Headed"})
    result = await orch._scrape_one_store("Headed", [], __import__("asyncio").Semaphore(1))
    assert result == []
    assert "Xvfb is not installed" in orch.store_stats["Headed"].stopped_reason


def test_config_reads_headless_false(tmp_path) -> None:
    cfg = {
        "stores": [
            {
                "name": "A",
                "homepage": "https://a.example/",
                "domain": "a.example",
                "headless": False,
            },
            {"name": "B", "homepage": "https://b.example/", "domain": "b.example"},
        ],
        "settings": {},
    }
    path = tmp_path / "stores.json"
    path.write_text(json.dumps(cfg))
    stores = {s.name: s for s in load_config(path).stores}
    assert stores["A"].headless is False
    assert stores["B"].headless is None


def test_shipped_config_sets_abercrombie_headed() -> None:
    stores = {s.name: s for s in load_config().stores}
    assert stores["Abercrombie"].headless is False
    assert stores["Hollister"].headless is None


async def test_session_store_asks_for_its_saved_session_and_others_do_not() -> None:
    pool = MagicMock()
    asked: list[dict] = []

    def page(**kwargs):
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=MagicMock())
        cm.__aexit__ = AsyncMock(return_value=False)
        asked.append(kwargs)
        return cm

    pool.page = MagicMock(side_effect=page)
    orch = ScrapingOrchestrator(headless=True, pool=pool, session_stores={"Kept"})
    orch._scrape_store_page = AsyncMock(return_value=[])
    sem = __import__("asyncio").Semaphore(1)
    await orch._scrape_one_store("Plain", [], sem)
    await orch._scrape_one_store("Kept", [], sem)
    assert asked == [{}, {"store": "Kept", "keep_session": True}]


def test_config_reads_keep_session(tmp_path) -> None:
    import json

    from get_store_url_and_tags.config import load_config

    path = tmp_path / "c.json"
    path.write_text(
        json.dumps(
            {
                "stores": [
                    {
                        "name": "A",
                        "homepage": "https://a.example",
                        "domain": "a.example",
                        "keep_session": True,
                    },
                    {"name": "B", "homepage": "https://b.example", "domain": "b.example"},
                ]
            }
        )
    )
    stores = {s.name: s for s in load_config(str(path)).stores}
    assert stores["A"].keep_session is True
    assert stores["B"].keep_session is False
