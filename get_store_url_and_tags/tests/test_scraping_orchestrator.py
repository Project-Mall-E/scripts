"""Tests for scraping.orchestrator."""

import asyncio
import json
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from get_store_url_and_tags.models import Product, StoreLink
from get_store_url_and_tags.scraping.orchestrator import (
    ScrapingOrchestrator,
    merge_duplicate_products,
)
from get_store_url_and_tags.utils.crawl_guard import CrawlGuard, StoreStopped


@pytest.mark.asyncio
async def test_run_empty_entries() -> None:
    orch = ScrapingOrchestrator(headless=True)
    result = await orch.run([], sequential=True)
    assert result == []


@pytest.mark.asyncio
async def test_run_max_urls_per_shop() -> None:
    entries = [
        StoreLink(name="StoreA", url="https://a.com/1", tags=[]),
        StoreLink(name="StoreA", url="https://a.com/2", tags=[]),
        StoreLink(name="StoreA", url="https://a.com/3", tags=[]),
    ]
    product = Product(
        store="StoreA",
        item_name="P",
        item_image_links=[],
        item_link="https://a.com/p/1",
        price="$10",
        tags=[],
    )
    mock_scraper = MagicMock()
    counter = iter(range(100))

    async def fake_scrape(*args, **kwargs):
        n = next(counter)
        return [replace(product, item_link=f"https://a.com/p/{n}")]

    mock_scraper.scrape = AsyncMock(side_effect=fake_scrape)
    mock_page = MagicMock()
    mock_page.add_init_script = AsyncMock()
    mock_context = MagicMock()
    mock_context.new_page = AsyncMock(return_value=mock_page)
    mock_context.close = AsyncMock()
    mock_context.__aenter__ = AsyncMock(return_value=mock_context)
    mock_context.__aexit__ = AsyncMock(return_value=None)
    mock_browser = MagicMock()
    mock_browser.new_context = AsyncMock(return_value=mock_context)
    mock_browser.close = AsyncMock()
    mock_p = MagicMock()
    mock_p.chromium.launch = AsyncMock(return_value=mock_browser)
    mock_playwright = MagicMock()
    mock_playwright.start = AsyncMock(return_value=mock_p)
    mock_p.stop = AsyncMock()
    mock_playwright.__aexit__ = AsyncMock(return_value=None)
    with patch(
        "get_store_url_and_tags.utils.browser.async_playwright",
        return_value=mock_playwright,
    ):
        with patch(
            "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store",
            return_value=mock_scraper,
        ):
            orch = ScrapingOrchestrator(headless=True)
            result = await orch.run(entries, max_urls_per_shop=2, sequential=True)
    assert len(result) == 2
    assert mock_scraper.scrape.call_count == 2


@pytest.mark.asyncio
async def test_run_sequential(sample_store_link, sample_product) -> None:
    entries = [sample_store_link]
    mock_scraper = MagicMock()
    mock_scraper.scrape = AsyncMock(return_value=[sample_product])
    mock_page = MagicMock()
    mock_page.add_init_script = AsyncMock()
    mock_context = MagicMock()
    mock_context.new_page = AsyncMock(return_value=mock_page)
    mock_context.close = AsyncMock()
    mock_context.__aenter__ = AsyncMock(return_value=mock_context)
    mock_context.__aexit__ = AsyncMock(return_value=None)
    mock_browser = MagicMock()
    mock_browser.new_context = AsyncMock(return_value=mock_context)
    mock_browser.close = AsyncMock()
    mock_p = MagicMock()
    mock_p.chromium.launch = AsyncMock(return_value=mock_browser)
    mock_playwright = MagicMock()
    mock_playwright.start = AsyncMock(return_value=mock_p)
    mock_p.stop = AsyncMock()
    mock_playwright.__aexit__ = AsyncMock(return_value=None)
    with patch(
        "get_store_url_and_tags.utils.browser.async_playwright",
        return_value=mock_playwright,
    ):
        with patch(
            "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store",
            return_value=mock_scraper,
        ):
            orch = ScrapingOrchestrator(headless=True)
            result = await orch.run(entries, sequential=True)
    assert len(result) == 1
    assert result[0].item_name == sample_product.item_name


@pytest.mark.asyncio
async def test_run_no_scraper_for_store() -> None:
    entries = [StoreLink(name="UnknownStore", url="https://x.com/cat", tags=[])]
    mock_page = MagicMock()
    mock_page.add_init_script = AsyncMock()
    mock_context = MagicMock()
    mock_context.new_page = AsyncMock(return_value=mock_page)
    mock_context.close = AsyncMock()
    mock_context.__aenter__ = AsyncMock(return_value=mock_context)
    mock_context.__aexit__ = AsyncMock(return_value=None)
    mock_browser = MagicMock()
    mock_browser.new_context = AsyncMock(return_value=mock_context)
    mock_browser.close = AsyncMock()
    mock_p = MagicMock()
    mock_p.chromium.launch = AsyncMock(return_value=mock_browser)
    mock_playwright = MagicMock()
    mock_playwright.start = AsyncMock(return_value=mock_p)
    mock_p.stop = AsyncMock()
    mock_playwright.__aexit__ = AsyncMock(return_value=None)
    with patch(
        "get_store_url_and_tags.utils.browser.async_playwright",
        return_value=mock_playwright,
    ):
        with patch(
            "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store", return_value=None
        ):
            orch = ScrapingOrchestrator(headless=True)
            result = await orch.run(entries, sequential=True)
    assert result == []


def _product(link, tags, images=None, descs=None, price="$10") -> Product:
    return Product(
        store="StoreA",
        item_name="Jean",
        item_image_links=images or [],
        item_link=link,
        price=price,
        tags=tags,
        item_descriptions=descs or [],
    )


def test_merge_keeps_one_product_found_on_three_category_pages_with_all_three_tag_sets() -> None:
    link = "https://a.com/p/1"
    pages = [
        ("https://a.com/mens/tops", ["Mens", "Tops"]),
        ("https://a.com/sale", ["Sale"]),
        ("https://a.com/new", ["New Arrivals"]),
    ]
    found = []
    for url, tags in pages:
        product = _product(link, tags)
        product.categories = [{"url": url, "tags": list(tags)}]
        found.append(product)
    merged, dups = merge_duplicate_products(found)
    assert len(merged) == 1 and dups == 2
    assert merged[0].categories == [{"url": u, "tags": t} for u, t in pages]
    assert merged[0].tags == ["Mens", "Tops", "Sale", "New Arrivals"]
    assert found[1].categories == [{"url": "https://a.com/sale", "tags": ["Sale"]}]


def test_merge_does_not_repeat_the_same_category_page() -> None:
    a = _product("https://a.com/p/1", ["x"])
    a.categories = [{"url": "https://a.com/c", "tags": ["x"]}]
    b = _product("https://a.com/p/1", ["x"])
    b.categories = [{"url": "https://a.com/c", "tags": ["x"]}]
    merged, _ = merge_duplicate_products([a, b])
    assert len(merged[0].categories) == 1


def test_merge_keeps_union_of_tags_in_first_seen_order() -> None:
    a = _product("https://a.com/p/1", ["Womens", "Jeans"])
    b = _product("https://a.com/p/1", ["New Arrivals", "Jeans"])
    merged, dups = merge_duplicate_products([a, b])
    assert len(merged) == 1
    assert dups == 1
    assert merged[0].tags == ["Womens", "Jeans", "New Arrivals"]


def test_merge_unions_images_and_descriptions_without_duplicates() -> None:
    a = _product("https://a.com/p/1", ["x"], images=["i1", "i2"], descs=["blue"])
    b = _product("https://a.com/p/1", ["y"], images=["i2", "i3"], descs=["blue", "slim"])
    merged, _ = merge_duplicate_products([a, b])
    assert merged[0].item_image_links == ["i1", "i2", "i3"]
    assert merged[0].item_descriptions == ["blue", "slim"]


def test_merge_matches_links_ignoring_fragment_and_trailing_slash() -> None:
    a = _product("https://a.com/p/1", ["x"])
    b = _product("https://a.com/p/1/#reviews", ["y"])
    merged, dups = merge_duplicate_products([a, b])
    assert len(merged) == 1 and dups == 1
    assert merged[0].tags == ["x", "y"]


def test_merge_keeps_different_links_and_does_not_change_inputs() -> None:
    a = _product("https://a.com/p/1", ["x"])
    b = _product("https://a.com/p/2", ["y"])
    c = _product("https://a.com/p/1", ["z"])
    merged, dups = merge_duplicate_products([a, b, c])
    assert [p.item_link for p in merged] == ["https://a.com/p/1", "https://a.com/p/2"]
    assert dups == 1
    assert a.tags == ["x"]


@pytest.mark.asyncio
async def test_run_merges_same_product_from_two_pages_and_logs_count(caplog) -> None:
    import logging

    entries = [
        StoreLink(name="StoreA", url="https://a.com/jeans", tags=["Womens", "Jeans"]),
        StoreLink(name="StoreA", url="https://a.com/new", tags=["New Arrivals"]),
    ]
    pages = {
        "https://a.com/jeans": [_product("https://a.com/p/1", ["Womens", "Jeans"])],
        "https://a.com/new": [_product("https://a.com/p/1", ["New Arrivals"])],
    }

    async def fake_scrape(page, url, *args, **kwargs):
        return pages[url]

    mock_scraper = MagicMock()
    mock_scraper.scrape = AsyncMock(side_effect=fake_scrape)
    mock_page = MagicMock()
    mock_page.add_init_script = AsyncMock()
    mock_context = MagicMock()
    mock_context.new_page = AsyncMock(return_value=mock_page)
    mock_context.close = AsyncMock()
    mock_browser = MagicMock()
    mock_browser.new_context = AsyncMock(return_value=mock_context)
    mock_browser.close = AsyncMock()
    mock_p = MagicMock()
    mock_p.chromium.launch = AsyncMock(return_value=mock_browser)
    mock_playwright = MagicMock()
    mock_playwright.start = AsyncMock(return_value=mock_p)
    mock_p.stop = AsyncMock()
    mock_playwright.__aexit__ = AsyncMock(return_value=None)
    with caplog.at_level(logging.INFO):
        with patch(
            "get_store_url_and_tags.utils.browser.async_playwright",
            return_value=mock_playwright,
        ):
            with patch(
                "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store",
                return_value=mock_scraper,
            ):
                result = await ScrapingOrchestrator(headless=True).run(entries, sequential=True)
    assert len(result) == 1
    assert result[0].tags == ["Womens", "Jeans", "New Arrivals"]
    assert any("[StoreA] Merged 1 duplicate" in r.getMessage() for r in caplog.records)


def _fake_playwright():
    mock_page = MagicMock()
    mock_page.add_init_script = AsyncMock()
    mock_context = MagicMock()
    mock_context.new_page = AsyncMock(return_value=mock_page)
    mock_context.close = AsyncMock()
    mock_browser = MagicMock()
    mock_browser.new_context = AsyncMock(return_value=mock_context)
    mock_browser.close = AsyncMock()
    mock_p = MagicMock()
    mock_p.chromium.launch = AsyncMock(return_value=mock_browser)
    mock_playwright = MagicMock()
    mock_playwright.start = AsyncMock(return_value=mock_p)
    mock_p.stop = AsyncMock()
    mock_playwright.__aexit__ = AsyncMock(return_value=None)
    return mock_playwright


@pytest.mark.asyncio
async def test_run_records_store_stats(sample_product) -> None:
    entries = [
        StoreLink(name="StoreA", url="https://a.com/1", tags=[]),
        StoreLink(name="StoreA", url="https://a.com/2", tags=[]),
    ]
    scraper = MagicMock()
    scraper.cards_dropped = 4
    scraper.scrape = AsyncMock(
        side_effect=[
            [replace(sample_product, item_link="https://a.com/p/1")],
            [replace(sample_product, item_link="https://a.com/p/2")],
        ]
    )
    with patch(
        "get_store_url_and_tags.utils.browser.async_playwright",
        return_value=_fake_playwright(),
    ):
        with patch(
            "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store",
            return_value=scraper,
        ):
            orch = ScrapingOrchestrator(headless=True)
            await orch.run(entries, sequential=True)
    stats = orch.store_stats["StoreA"]
    assert (stats.urls_scraped, stats.products, stats.cards_dropped, stats.error) == (2, 2, 4, None)


@pytest.mark.asyncio
async def test_run_records_store_error() -> None:
    entries = [StoreLink(name="StoreA", url="https://a.com/1", tags=[])]
    scraper = MagicMock()
    scraper.scrape = AsyncMock(side_effect=RuntimeError("boom"))
    with patch(
        "get_store_url_and_tags.utils.browser.async_playwright",
        return_value=_fake_playwright(),
    ):
        with patch(
            "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store",
            return_value=scraper,
        ):
            orch = ScrapingOrchestrator(headless=True)
            await orch.run(entries, sequential=False)
    assert orch.store_stats["StoreA"].error == "boom"


def _probe_orchestrator(structured=(), probe=2, parser_found=None):
    """Orchestrator with a fake scraper in place of the page work; returns (orch, scraper)."""
    scraper = MagicMock()
    scraper.scrape = AsyncMock(return_value=[])
    scraper.cards_dropped = 0
    scraper.style_group_id = MagicMock(return_value=None)
    settings = SimpleNamespace(fallback_probe_pages=probe)
    orch = ScrapingOrchestrator(
        headless=True, settings=settings, structured_stores=structured, pool=MagicMock()
    )
    orch.robots_checker = MagicMock()
    return orch, scraper


def _entries(n):
    return [StoreLink(name="NoParser", url=f"https://np.com/c/{i}", tags=[]) for i in range(n)]


@pytest.mark.asyncio
async def test_fallback_store_stops_after_probe_pages_with_no_products(caplog) -> None:
    orch, scraper = _probe_orchestrator(probe=2)
    with (
        patch(
            "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store", return_value=None
        ),
        patch(
            "get_store_url_and_tags.scraping.orchestrator.StructuredScraper", return_value=scraper
        ),
    ):
        result = await orch._scrape_store_page(MagicMock(), "NoParser", _entries(10))
    assert result == []
    assert scraper.scrape.call_count == 2
    stats = orch.store_stats["NoParser"]
    assert "no parser and no structured data" in stats.stopped_reason
    assert sum("Stopping:" in r.message for r in caplog.records) == 1


@pytest.mark.asyncio
async def test_fallback_store_keeps_going_while_pages_give_products() -> None:
    orch, scraper = _probe_orchestrator(probe=2)
    product = _product("https://np.com/p/1", [])
    calls = iter([[], [product], [], [], [product]])
    scraper.scrape = AsyncMock(side_effect=lambda *a, **k: next(calls))
    with (
        patch(
            "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store", return_value=None
        ),
        patch(
            "get_store_url_and_tags.scraping.orchestrator.StructuredScraper", return_value=scraper
        ),
    ):
        await orch._scrape_store_page(MagicMock(), "NoParser", _entries(10))
    assert scraper.scrape.call_count == 4  # empty, hit, empty, empty -> stop
    assert orch.store_stats["NoParser"].stopped_reason is not None


@pytest.mark.asyncio
async def test_structured_store_loads_every_url_even_with_no_products() -> None:
    orch, scraper = _probe_orchestrator(structured=["NoParser"], probe=2)
    with patch(
        "get_store_url_and_tags.scraping.orchestrator.StructuredScraper", return_value=scraper
    ):
        await orch._scrape_store_page(MagicMock(), "NoParser", _entries(6))
    assert scraper.scrape.call_count == 6
    assert orch.store_stats["NoParser"].stopped_reason is None


@pytest.mark.asyncio
async def test_registered_parser_store_loads_every_url_even_with_no_products() -> None:
    orch, scraper = _probe_orchestrator(probe=2)
    with patch(
        "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store", return_value=scraper
    ):
        await orch._scrape_store_page(MagicMock(), "NoParser", _entries(5))
    assert scraper.scrape.call_count == 5


@pytest.mark.asyncio
async def test_probe_pages_zero_turns_the_stop_off() -> None:
    orch, scraper = _probe_orchestrator(probe=0)
    with (
        patch(
            "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store", return_value=None
        ),
        patch(
            "get_store_url_and_tags.scraping.orchestrator.StructuredScraper", return_value=scraper
        ),
    ):
        await orch._scrape_store_page(MagicMock(), "NoParser", _entries(5))
    assert scraper.scrape.call_count == 5


# --- order of category pages: never read first, then the oldest read ---
def _ten_categories(store="StoreA"):
    return [StoreLink(name=store, url=f"https://a.com/c/{i}", tags=[]) for i in range(10)]


async def _ordered_run(state_path, entries, budget=None, empty=(), **run_kwargs):
    """One run with its own guard on the shared state file; returns the category numbers read.

    Each page takes one page of the budget, as CardScraper does, and a stopped store gives []."""
    guard = CrawlGuard(state_path=state_path, delay_min=0, delay_max=0, default_budget=budget)
    read: list[int] = []

    async def fake_scrape(page, url, *args, **kwargs):
        try:
            await guard.before_page("StoreA", "a.com")
        except StoreStopped:
            return []
        number = int(url.rsplit("/", 1)[-1])
        read.append(number)
        return [] if number in empty else [_product(f"https://a.com/p/{number}", [])]

    scraper = MagicMock()
    scraper.scrape = AsyncMock(side_effect=fake_scrape)
    with (
        patch(
            "get_store_url_and_tags.utils.browser.async_playwright",
            return_value=_fake_playwright(),
        ),
        patch(
            "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store",
            return_value=scraper,
        ),
    ):
        orch = ScrapingOrchestrator(headless=True, guard=guard)
        orch.robots_checker.crawl_delay = AsyncMock(return_value=None)
        await orch.run(entries, sequential=True, **run_kwargs)
    return read


def _next_day(state_path) -> None:
    """Give the store its daily budget back."""
    state = json.loads(state_path.read_text())
    state["day"] = "2000-01-01"
    state_path.write_text(json.dumps(state))


@pytest.mark.asyncio
async def test_second_run_starts_with_the_categories_the_budget_did_not_reach(tmp_path) -> None:
    path = tmp_path / "state.json"
    assert await _ordered_run(path, _ten_categories(), budget=6) == [0, 1, 2, 3, 4, 5]
    _next_day(path)
    # 6 to 9 were stopped by the budget, so they are still "never read"; then the oldest reads.
    assert await _ordered_run(path, _ten_categories(), budget=6) == [6, 7, 8, 9, 0, 1]
    _next_day(path)
    assert await _ordered_run(path, _ten_categories(), budget=6) == [2, 3, 4, 5, 6, 7]


@pytest.mark.asyncio
async def test_max_urls_per_shop_takes_the_first_urls_after_the_ordering(tmp_path) -> None:
    path = tmp_path / "state.json"
    entries = _ten_categories()
    assert await _ordered_run(path, entries, max_urls_per_shop=3) == [0, 1, 2]
    assert await _ordered_run(path, entries, max_urls_per_shop=3) == [3, 4, 5]


@pytest.mark.asyncio
async def test_empty_category_counts_as_read_but_is_not_marked_fetched(tmp_path) -> None:
    path = tmp_path / "state.json"
    entries = _ten_categories()[:3]
    await _ordered_run(path, entries, empty={0})
    assert await _ordered_run(path, entries) == [0, 1, 2]  # oldest first, not "never read" first
    guard = CrawlGuard(state_path=path)
    guard.mark_category_tried("https://a.com/new-empty")
    assert not guard.should_skip_unchanged("StoreA", "https://a.com/new-empty", "2000-01-01")
    path.unlink()
    await _ordered_run(path, entries[:1], empty={0})
    assert await _ordered_run(path, entries) == [1, 2, 0]


@pytest.mark.asyncio
async def test_run_keeps_the_order_of_stores(tmp_path) -> None:
    guard = CrawlGuard(state_path=tmp_path / "state.json")
    guard.mark_category_tried("https://a.com/c/0")
    entries = [*_ten_categories()[:2], StoreLink(name="StoreB", url="https://b.com/c/0", tags=[])]
    orch = ScrapingOrchestrator(headless=True, guard=guard, pool=MagicMock())
    orch.pool.close = AsyncMock()
    orch._scrape_one_store = AsyncMock(return_value=[])
    await orch.run(entries, sequential=True)
    calls = [(c.args[0], [e.url for e in c.args[1]]) for c in orch._scrape_one_store.call_args_list]
    assert calls == [
        ("StoreA", ["https://a.com/c/1", "https://a.com/c/0"]),
        ("StoreB", ["https://b.com/c/0"]),
    ]


def test_category_order_times_outlive_the_recent_page_window(tmp_path) -> None:
    path = tmp_path / "state.json"
    guard = CrawlGuard(state_path=path, recent_days=7)
    day = 86400
    guard.mark_category_fetched("https://a.com/c/month", time.time() - 30 * day)
    guard.mark_category_fetched("https://a.com/c/quarter", time.time() - 90 * day)
    guard.save_state()
    again = CrawlGuard(state_path=path, recent_days=7)
    assert again.category_last_read("https://a.com/c/month/#x") > 0
    assert again.category_last_read("https://a.com/c/quarter") == 0
    assert not again.should_skip_unchanged("A", "https://a.com/c/month", "2000-01-01")


def test_state_from_before_tries_were_kept_orders_by_fetch_time(tmp_path) -> None:
    path = tmp_path / "state.json"
    fetched = time.time() - 3600
    path.write_text(json.dumps({"category_fetched_at": {"https://a.com/c/1": fetched}}))
    assert CrawlGuard(state_path=path).category_last_read("https://a.com/c/1") == fetched


async def test_cancelled_store_task_keeps_the_other_stores(sample_product) -> None:
    entries = [
        StoreLink(name="StoreA", url="https://a.com/1", tags=[]),
        StoreLink(name="StoreB", url="https://b.com/1", tags=[]),
    ]
    orch = ScrapingOrchestrator(headless=True, pool=MagicMock())

    async def one_store(store_name, store_entries, semaphore, wait_first=False):
        if store_name == "StoreA":
            raise asyncio.CancelledError
        return [sample_product]

    orch._scrape_one_store = one_store

    assert await orch.run(entries) == [sample_product]
    assert orch.store_stats["StoreA"].error == "CancelledError"
    assert "StoreB" not in orch.store_stats


async def test_cancelling_the_run_still_cancels_it() -> None:
    entries = [StoreLink(name="StoreA", url="https://a.com/1", tags=[])]
    orch = ScrapingOrchestrator(headless=True, pool=MagicMock())
    started = asyncio.Event()

    async def one_store(store_name, store_entries, semaphore, wait_first=False):
        started.set()
        await asyncio.Event().wait()

    orch._scrape_one_store = one_store
    task = asyncio.create_task(orch.run(entries))
    await started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
