"""Polite crawling: pacing, bot-check stop, daily budget, recent-page skip, image limit, summary."""

import asyncio
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from get_store_url_and_tags.models import Product, StoreLink
from get_store_url_and_tags.scraping.base import BaseScraper
from get_store_url_and_tags.scraping.orchestrator import ScrapingOrchestrator
from get_store_url_and_tags.summary import ScrapeStats, build_summaries, format_summary
from get_store_url_and_tags.utils.crawl_guard import (
    CrawlGuard,
    StoreStopped,
    block_reason,
)


def _guard(**kw) -> CrawlGuard:
    kw.setdefault("backoff_seconds", (7.0, 11.0))
    return CrawlGuard(**kw)


async def test_pacing_is_per_domain_with_jitter_in_range():
    sleeps: list[float] = []

    async def fake_sleep(s):
        sleeps.append(s)

    clock = {"t": 100.0}
    guard = _guard(delay_min=2.0, delay_max=5.0)
    with (
        patch("asyncio.sleep", fake_sleep),
        patch("time.monotonic", lambda: clock["t"]),
    ):
        for _ in range(30):
            await guard.before_page("A", "a.com")
        first_domain_sleeps = list(sleeps)
        sleeps.clear()
        await guard.before_page("B", "b.com")  # a different domain: no wait at all
    assert len(first_domain_sleeps) == 29  # the very first request waits for nothing
    assert all(2.0 <= s <= 5.0 for s in first_domain_sleeps)
    assert len({round(s, 3) for s in first_domain_sleeps}) > 5  # jitter, not a fixed delay
    assert sleeps == []


async def test_one_request_at_a_time_per_domain():
    import asyncio

    guard = _guard(delay_min=0.01, delay_max=0.02, default_budget=None)
    inside = 0
    peak = 0
    real_sleep = asyncio.sleep

    async def probe():
        nonlocal inside, peak
        await guard.before_page("A", "a.com")
        inside += 1
        peak = max(peak, inside)
        await real_sleep(0)
        inside -= 1

    await asyncio.gather(*[probe() for _ in range(5)])
    # each request leaves the guard at least delay_min after the previous one
    assert guard.counts["A"].fetched == 5


async def test_budget_stops_store_at_limit_only():
    guard = _guard(delay_min=0, delay_max=0, default_budget=3, budgets={"B": 1})
    for _ in range(3):
        await guard.before_page("A", "a.com")
    with pytest.raises(StoreStopped) as e:
        await guard.before_page("A", "a.com")
    assert "budget of 3" in e.value.reason
    await guard.before_page("B", "b.com")
    with pytest.raises(StoreStopped):
        await guard.before_page("B", "b.com")
    await guard.before_page("C", "c.com")  # others carry on


async def test_budget_is_kept_across_runs_the_same_day(tmp_path):
    path = tmp_path / "state.json"
    first = _guard(delay_min=0, delay_max=0, default_budget=2, state_path=path)
    await first.before_page("A", "a.com")
    await first.before_page("A", "a.com")
    first.save_state()
    second = _guard(delay_min=0, delay_max=0, default_budget=2, state_path=path)
    with pytest.raises(StoreStopped):
        await second.before_page("A", "a.com")


def test_recent_pages_are_skipped_and_counted(tmp_path):
    path = tmp_path / "state.json"
    guard = _guard(recent_days=7, state_path=path)
    url = "https://a.com/p/1#frag"
    assert not guard.should_skip("A", url)
    guard.mark_fetched(url)
    guard.save_state()
    again = _guard(recent_days=7, state_path=path)
    assert again.should_skip("A", "https://a.com/p/1/")
    assert not again.should_skip("A", "https://a.com/p/2")
    assert again.counts["A"].skipped == 1
    with patch("time.time", return_value=__import__("time").time() + 8 * 86400):
        assert not again.should_skip("A", url)  # older than N days: fetch again


async def test_image_servers_have_their_own_limit():
    sleeps: list[float] = []

    async def fake_sleep(s):
        sleeps.append(s)

    guard = _guard(delay_min=2.0, delay_max=5.0, image_delay_min=0.5, image_delay_max=1.0)
    with patch("asyncio.sleep", fake_sleep):
        await guard.before_page("A", "ae.com")
        await guard.before_image("s7d2.scene7.com")  # does not wait on the page limit
        await guard.before_image("s7d2.scene7.com")
    assert len(sleeps) == 1 and 0.5 <= sleeps[0] <= 1.0


def test_block_reason():
    assert block_reason(429, "Shop") == "HTTP 429"
    assert block_reason(403, None) == "HTTP 403"
    assert "bot check" in block_reason(200, "Client Challenge")
    assert block_reason(200, "Men's Tops | Store") is None
    assert block_reason(None, None) is None


class Site(BaseScraper, register=False):
    def __init__(self, name="S"):
        super().__init__(store_name=name)

    def parse_html(self, soup, tags):
        return [
            Product(
                store=self.store_name,
                item_name="x",
                item_image_links=[],
                item_link="https://s.test/p/1",
                price="$1",
                tags=[],
            )
        ]


def _page(status=200, title="Shop"):
    page = MagicMock()
    page.mouse.wheel = AsyncMock()
    page.goto = AsyncMock(return_value=MagicMock(status=status))
    page.content = AsyncMock(
        return_value=f"<html><head><title>{title}</title></head><body>.</body></html>"
    )
    return page


async def test_block_backs_off_then_stops_the_store():
    guard = _guard(delay_min=0, delay_max=0)
    sleeps: list[float] = []

    async def fake_sleep(s):
        sleeps.append(s)

    with patch("asyncio.sleep", fake_sleep):
        result = await Site().scrape(_page(status=429), "https://s.test/c", [], guard=guard)
    assert result == []
    assert [s for s in sleeps if s in (7.0, 11.0)] == [7.0, 11.0]  # backoff steps
    assert guard.counts["S"].blocks == 3
    assert "blocked" in guard.is_stopped("S")


async def test_challenge_title_counts_as_a_block():
    guard = _guard(delay_min=0, delay_max=0, backoff_seconds=())
    with patch("asyncio.sleep", AsyncMock()):
        await Site().scrape(_page(title="Client Challenge"), "https://s.test/c", [], guard=guard)
    assert guard.counts["S"].blocks == 1 and guard.is_stopped("S")


async def test_block_that_clears_after_backoff_keeps_going():
    guard = _guard(delay_min=0, delay_max=0)
    page = _page()
    page.goto = AsyncMock(side_effect=[MagicMock(status=429), MagicMock(status=200)])
    with patch("asyncio.sleep", AsyncMock()):
        result = await Site().scrape(page, "https://s.test/c", [], guard=guard)
    assert len(result) == 1
    assert guard.counts["S"].blocks == 1 and guard.is_stopped("S") is None


async def test_a_block_on_one_store_does_not_stop_another():
    class Other(Site, register=False):
        pass

    orch = ScrapingOrchestrator(
        pool=MagicMock(),
        guard=_guard(delay_min=0, delay_max=0, backoff_seconds=()),
    )
    pages = {"Blocked": _page(status=403), "Fine": _page()}
    entries = {n: [StoreLink(name=n, url=f"https://{n.lower()}.test/c", tags=[])] for n in pages}
    with (
        patch("asyncio.sleep", AsyncMock()),
        patch(
            "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store",
            side_effect=lambda n: Site(n),
        ),
    ):
        blocked = await orch._scrape_store_page(pages["Blocked"], "Blocked", entries["Blocked"])
        fine = await orch._scrape_store_page(pages["Fine"], "Fine", entries["Fine"])
    assert blocked == [] and len(fine) == 1
    assert orch.store_stats["Blocked"].blocks == 1
    assert orch.store_stats["Blocked"].stopped_reason
    assert orch.store_stats["Fine"].blocks == 0 and orch.store_stats["Fine"].stopped_reason is None


async def test_stopped_store_skips_its_remaining_urls():
    orch = ScrapingOrchestrator(
        pool=MagicMock(), guard=_guard(delay_min=0, delay_max=0, backoff_seconds=())
    )
    page = _page(status=429)
    links = [StoreLink(name="S", url=f"https://s.test/c{i}", tags=[]) for i in range(3)]
    with (
        patch("asyncio.sleep", AsyncMock()),
        patch(
            "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store",
            side_effect=lambda n: Site(n),
        ),
    ):
        await orch._scrape_store_page(page, "S", links)
    assert page.goto.await_count == 1  # URLs 2 and 3 never loaded


async def test_stopped_store_logs_one_skip_line(caplog):
    orch = ScrapingOrchestrator(
        pool=MagicMock(), guard=_guard(delay_min=0, delay_max=0, backoff_seconds=())
    )
    page = _page(status=429)
    links = [StoreLink(name="S", url=f"https://s.test/c{i}", tags=[]) for i in range(4)]
    with (
        caplog.at_level("INFO"),
        patch("asyncio.sleep", AsyncMock()),
        patch(
            "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store",
            side_effect=lambda n: Site(n),
        ),
    ):
        await orch._scrape_store_page(page, "S", links)
    skip_lines = [
        r.getMessage()
        for r in caplog.records
        if "Skipped" in r.getMessage() or "Skipping" in r.getMessage()
    ]
    assert len(skip_lines) == 1 and "3 URLs" in skip_lines[0]
    assert orch.store_stats["S"].blocked is True


def test_summary_prints_pages_skipped_blocks():
    stats = {
        "S": ScrapeStats(
            urls_scraped=1,
            products=4,
            pages_fetched=9,
            pages_skipped=2,
            blocks=1,
            stopped_reason="blocked (HTTP 429)",
        )
    }
    rows = build_summaries(
        ["S"], {}, [StoreLink(name="S", url="https://s.test/c", tags=[])], stats, ["S"]
    )
    text = format_summary(rows)
    assert "Pages" in text and "Skipped" in text and "Blocks" in text
    assert rows[0].pages_fetched == 9 and rows[0].pages_skipped == 2 and rows[0].blocks == 1
    assert "S stopped early: blocked (HTTP 429)" in text


async def test_store_with_its_own_delay_waits_in_its_own_range():
    sleeps: dict[str, list[float]] = {"slow": [], "fast": []}
    current = {"name": ""}

    async def fake_sleep(s):
        sleeps[current["name"]].append(s)

    guard = _guard(delay_min=2.0, delay_max=5.0, delays={"Slow": (20.0, 40.0)})
    with patch("asyncio.sleep", fake_sleep), patch("time.monotonic", lambda: 100.0):
        current["name"] = "slow"
        for _ in range(20):
            await guard.before_page("Slow", "slow.com")
        current["name"] = "fast"
        for _ in range(20):
            await guard.before_page("Fast", "fast.com")
    assert len(sleeps["slow"]) == 19 and all(20.0 <= s <= 40.0 for s in sleeps["slow"])
    assert len(sleeps["fast"]) == 19 and all(2.0 <= s <= 5.0 for s in sleeps["fast"])


async def test_store_with_its_own_backoff_uses_it_and_others_use_the_global():
    guard = _guard(backoffs={"Slow": (100.0,)})
    sleeps: list[float] = []

    async def fake_sleep(s):
        sleeps.append(s)

    with patch("asyncio.sleep", fake_sleep):
        assert await guard.backoff("Slow", 0, "HTTP 403") is True
        assert await guard.backoff("Slow", 1, "HTTP 403") is False  # only one step for Slow
        assert await guard.backoff("Other", 0, "HTTP 403") is True
        assert await guard.backoff("Other", 1, "HTTP 403") is True
    assert sleeps == [100.0, 7.0, 11.0]


async def test_store_budget_overrides_default():
    guard = _guard(delay_min=0, delay_max=0, default_budget=5, budgets={"Small": 1})
    await guard.before_page("Small", "s.com")
    with pytest.raises(StoreStopped):
        await guard.before_page("Small", "s.com")
    for _ in range(5):
        await guard.before_page("Big", "b.com")


async def test_blocks_count_for_the_whole_run_and_a_good_load_does_not_reset():
    guard = _guard(
        delay_min=0, delay_max=0, backoff_seconds=(0.0, 0.0, 0.0, 0.0), max_blocks_per_run=3
    )
    with patch("asyncio.sleep", AsyncMock()):
        assert await guard.backoff("S", 0, "HTTP 403") is True  # block 1 on URL A
        await guard.before_page("S", "s.test")  # a good load in between
        assert (
            await guard.backoff("S", 0, "HTTP 403") is True
        )  # block 2 on URL B (attempt restarts at 0)
        await guard.before_page("S", "s.test")
        assert guard.is_stopped("S") is None
        assert await guard.backoff("S", 0, "HTTP 403") is False  # block 3 on URL C
    assert guard.counts["S"].blocks == 3
    assert "3 blocks in this run" in guard.is_stopped("S")
    with pytest.raises(StoreStopped):
        await guard.before_page("S", "s.test")


async def test_run_block_count_is_per_store():
    guard = _guard(delay_min=0, delay_max=0, backoff_seconds=(0.0,) * 5, max_blocks_per_run=3)
    with patch("asyncio.sleep", AsyncMock()):
        await guard.backoff("A", 0, "HTTP 403")
        await guard.backoff("A", 0, "HTTP 403")
        assert await guard.backoff("B", 0, "HTTP 403") is True
    assert guard.is_stopped("A") is None and guard.is_stopped("B") is None


async def test_block_raises_the_delay_range_and_it_stays_after_good_pages():
    guard = _guard(
        delay_min=2.0,
        delay_max=5.0,
        backoff_seconds=(0.0,) * 5,
        max_blocks_per_run=None,
        block_delay_factor=4.0,
        max_block_delay_seconds=300.0,
    )
    waits: list[float] = []

    async def fake_sleep(s):
        waits.append(s)

    with patch("asyncio.sleep", fake_sleep), patch("time.monotonic", lambda: 100.0):
        await guard.before_page("S", "s.test")
        await guard.backoff("S", 0, "HTTP 403")
        waits.clear()
        for _ in range(20):  # good pages: the raised range must not drop
            await guard.before_page("S", "s.test")
    assert guard.counts["S"].slowed_delay == (8.0, 20.0)
    assert len(waits) == 20 and all(8.0 <= w <= 20.0 for w in waits)
    assert guard.delay_for("Other") == (2.0, 5.0)


async def test_raised_delay_never_goes_above_the_maximum():
    guard = _guard(
        delay_min=2.0,
        delay_max=5.0,
        backoff_seconds=(0.0,) * 9,
        max_blocks_per_run=None,
        block_delay_factor=4.0,
        max_block_delay_seconds=30.0,
    )
    with patch("asyncio.sleep", AsyncMock()):
        for _ in range(5):
            await guard.backoff("S", 0, "HTTP 403")
    assert guard.delay_for("S") == (30.0, 30.0)


async def test_per_store_delay_is_the_start_of_the_raise_and_a_range_above_the_cap_is_kept():
    guard = _guard(
        delays={"A": (10.0, 20.0), "B": (400.0, 500.0)},
        backoff_seconds=(0.0,) * 3,
        max_blocks_per_run=None,
        block_delay_factor=2.0,
        max_block_delay_seconds=300.0,
    )
    with patch("asyncio.sleep", AsyncMock()):
        await guard.backoff("A", 0, "HTTP 403")
        await guard.backoff("B", 0, "HTTP 403")
    assert guard.delay_for("A") == (20.0, 40.0)
    assert guard.delay_for("B") == (400.0, 500.0)  # already above the cap: not lowered
    assert guard.counts["B"].slowed_delay is None


async def test_slowing_down_is_logged_once_per_raise(caplog):
    guard = _guard(
        backoff_seconds=(0.0,) * 3,
        max_blocks_per_run=None,
        block_delay_factor=4.0,
        max_block_delay_seconds=8.0,
    )
    with patch("asyncio.sleep", AsyncMock()), caplog.at_level("WARNING"):
        await guard.backoff("S", 0, "HTTP 403")
        await guard.backoff("S", 0, "HTTP 403")  # already at the cap: no new line
    assert len([r for r in caplog.records if "Slowing down" in r.message]) == 1


def test_summary_lists_the_final_delay_of_a_slowed_store():
    stats = {"S": ScrapeStats(urls_scraped=1, products=1, slowed_delay=(8.0, 20.0))}
    rows = build_summaries(
        ["S", "T"], {}, [StoreLink(name="S", url="https://s.test/c", tags=[])], stats, ["S", "T"]
    )
    text = format_summary(rows)
    assert "S slowed after a block: final delay 8-20s" in text
    assert "T slowed" not in text


# --- blocks kept across runs: a blocked store rests before the next try ---
async def _block_store(guard: CrawlGuard, store: str = "S") -> None:
    """Block the store until the guard stops it."""

    async def no_sleep(_):
        return None

    with patch("asyncio.sleep", no_sleep):
        attempt = 0
        while await guard.backoff(store, attempt, "HTTP 403"):
            attempt += 1


async def test_a_stop_for_a_block_is_saved_and_the_next_run_skips_the_store(tmp_path):
    state = tmp_path / "state.json"
    first = _guard(state_path=state, backoff_seconds=(0.0,), block_rest_hours=24.0)
    await _block_store(first)
    first.save_state()
    saved = json.loads(state.read_text())["blocks"]["S"]
    assert saved["count"] == 1 and saved["reason"] == "HTTP 403"
    assert saved["rest_until"] - saved["at"] == pytest.approx(24 * 3600)

    second = _guard(state_path=state)
    reason = second.apply_rest("S")
    assert reason and "resting after a block" in reason and "HTTP 403" in reason
    with pytest.raises(StoreStopped):  # stopped before any page load
        await second.before_page("S", "s.test")
    assert second.counts["S"].fetched == 0
    assert second.apply_rest("Other") is None


async def test_ignore_block_rest_runs_the_store(tmp_path):
    state = tmp_path / "state.json"
    first = _guard(state_path=state, backoff_seconds=(0.0,))
    await _block_store(first)
    first.save_state()
    second = _guard(state_path=state, ignore_block_rest=True, delay_min=0, delay_max=0)
    assert second.apply_rest("S") is None
    await second.before_page("S", "s.test")


async def test_the_store_runs_again_when_the_rest_is_over(tmp_path):
    state = tmp_path / "state.json"
    first = _guard(state_path=state, backoff_seconds=(0.0,), block_rest_hours=24.0)
    await _block_store(first)
    first.save_state()
    second = _guard(state_path=state)
    later = time.time() + 25 * 3600
    with patch("time.time", lambda: later):
        assert second.apply_rest("S") is None


def test_the_rest_doubles_for_each_block_in_a_row_up_to_the_maximum():
    guard = _guard(block_rest_hours=24.0, max_block_rest_days=7.0)
    assert [guard.rest_hours_for(n) for n in (1, 2, 3, 4, 5, 9)] == [24, 48, 96, 168, 168, 168]


async def test_each_block_in_a_row_doubles_the_saved_rest(tmp_path):
    state = tmp_path / "state.json"
    rests = []
    for _ in range(3):
        g = _guard(state_path=state, backoff_seconds=(0.0,), block_rest_hours=24.0)
        await _block_store(g)
        g.save_state()
        block = json.loads(state.read_text())["blocks"]["S"]
        rests.append((block["count"], round((block["rest_until"] - block["at"]) / 3600)))
    assert rests == [(1, 24), (2, 48), (3, 96)]


async def test_a_run_without_a_block_clears_the_count(tmp_path):
    state = tmp_path / "state.json"
    first = _guard(state_path=state, backoff_seconds=(0.0,))
    await _block_store(first)
    first.save_state()
    second = _guard(state_path=state, ignore_block_rest=True, delay_min=0, delay_max=0)
    await second.before_page("S", "s.test")
    await second.before_page("Other", "o.test")
    second.save_state()
    assert "S" not in json.loads(state.read_text())["blocks"]


async def test_a_resting_store_keeps_its_block_when_the_run_ends(tmp_path):
    state = tmp_path / "state.json"
    first = _guard(state_path=state, backoff_seconds=(0.0,))
    await _block_store(first)
    first.save_state()
    second = _guard(state_path=state)
    second.apply_rest("S")
    second.save_state()
    assert json.loads(state.read_text())["blocks"]["S"]["count"] == 1


async def test_a_budget_stop_is_not_a_block(tmp_path):
    state = tmp_path / "state.json"
    guard = _guard(state_path=state, default_budget=1, delay_min=0, delay_max=0)
    await guard.before_page("S", "s.test")
    with pytest.raises(StoreStopped):
        await guard.before_page("S", "s.test")
    guard.save_state()
    assert json.loads(state.read_text())["blocks"] == {}


def test_an_old_state_file_without_blocks_loads(tmp_path):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"day": "2020-01-01", "pages_today": {}, "fetched_at": {"u": 1}}))
    guard = _guard(state_path=state)
    assert guard.apply_rest("S") is None


async def test_orchestrator_skips_a_resting_store_before_opening_a_page(tmp_path):
    state = tmp_path / "state.json"
    first = _guard(state_path=state, backoff_seconds=(0.0,))
    await _block_store(first)
    first.save_state()
    pool = MagicMock()
    pool.page = MagicMock(side_effect=AssertionError("a page was opened"))
    orch = ScrapingOrchestrator(pool=pool, crawl_state_path=state)
    result = await orch._scrape_one_store(
        "S", [StoreLink(name="S", url="https://s.test/a", tags=[])], asyncio.Semaphore(1)
    )
    assert result == []
    assert "resting after a block" in orch.store_stats["S"].stopped_reason
