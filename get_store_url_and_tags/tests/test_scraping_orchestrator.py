"""Tests for scraping.orchestrator."""

from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from get_store_url_and_tags.models import Product, StoreLink
from get_store_url_and_tags.scraping.orchestrator import (
    ScrapingOrchestrator,
    merge_duplicate_products,
)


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
