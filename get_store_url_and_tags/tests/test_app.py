"""Tests for app."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from get_store_url_and_tags.app import (
    PipelineOptions,
    _get_storage_provider,
    run_pipeline,
)
from get_store_url_and_tags.config import Config, Settings
from get_store_url_and_tags.models import Product, StoreLink
from get_store_url_and_tags.models.store import StoreDefinition


def _make_config() -> Config:
    store = StoreDefinition(
        name="TestStore",
        homepage="https://www.teststore.com",
        domain="teststore.com",
    )
    return Config(stores=[store], settings=Settings())


def test_pipeline_options_defaults() -> None:
    opts = PipelineOptions()
    assert opts.stores_filter is None
    assert opts.headless is True
    assert opts.dump_urls is False
    assert opts.disable_fetch_clothing_items is False
    assert opts.category is None
    assert opts.store_in_database is False
    assert opts.delete_stale_items_days is None


def test_get_storage_provider_returns_supabase_by_default() -> None:
    with patch.dict("os.environ", {"STORAGE_BACKEND": ""}, clear=False):
        provider = _get_storage_provider()
    from get_store_url_and_tags.storage import SupabaseStorageProvider

    assert isinstance(provider, SupabaseStorageProvider)


@pytest.mark.parametrize("backend", ["firestore", "supabse"])
def test_get_storage_provider_rejects_other_backends(backend: str) -> None:
    with patch.dict("os.environ", {"STORAGE_BACKEND": backend}, clear=False):
        with pytest.raises(ValueError, match=f"STORAGE_BACKEND='{backend}' is not supported"):
            _get_storage_provider()


def test_get_storage_provider_returns_supabase_when_configured() -> None:
    with patch.dict(
        "os.environ",
        {
            "STORAGE_BACKEND": "supabase",
            "SUPABASE_URL": "https://x.supabase.co",
            "SUPABASE_SERVICE_ROLE_KEY": "secret",
        },
        clear=False,
    ):
        provider = _get_storage_provider()
    from get_store_url_and_tags.storage import SupabaseStorageProvider

    assert isinstance(provider, SupabaseStorageProvider)


@pytest.mark.asyncio
async def test_run_pipeline_returns_entries_and_products() -> None:
    config = _make_config()
    options = PipelineOptions(
        stores_filter=["TestStore"],
        disable_fetch_clothing_items=False,
        debug_dir=Path("/tmp/test_debug"),
    )
    link = StoreLink(name="TestStore", url="https://test.com/cat", tags=["Womens"])
    product = Product(
        store="TestStore",
        item_name="P",
        item_image_links=[],
        item_link="https://test.com/p/1",
        price="$10",
        tags=[],
    )
    with patch("get_store_url_and_tags.app.DiscoveryOrchestrator") as mock_orch_class:
        mock_orch = MagicMock()
        mock_orch.run = AsyncMock(return_value=[link])
        mock_orch.close = AsyncMock()
        mock_orch_class.return_value = mock_orch
        with patch(
            "get_store_url_and_tags.scraping.orchestrator.ScrapingOrchestrator"
        ) as mock_scrape_class:
            mock_scrape = MagicMock()
            mock_scrape.run = AsyncMock(return_value=[product])
            mock_scrape_class.return_value = mock_scrape
            result = await run_pipeline(config, options)
    assert len(result.entries) == 1
    assert result.entries[0].url == link.url
    assert result.products is not None
    assert len(result.products) == 1
    assert result.products[0].item_name == "P"


@pytest.mark.asyncio
async def test_run_pipeline_category_filter() -> None:
    config = _make_config()
    options = PipelineOptions(
        stores_filter=["TestStore"],
        category="Womens/Tops",
        disable_fetch_clothing_items=True,
        debug_dir=Path("/tmp/test_debug"),
    )
    matching = StoreLink(name="TestStore", url="https://test.com/w/tops", tags=["Womens", "Tops"])
    non_matching = StoreLink(
        name="TestStore", url="https://test.com/m/jeans", tags=["Mens", "Jeans"]
    )
    with patch("get_store_url_and_tags.app.DiscoveryOrchestrator") as mock_orch_class:
        mock_orch = MagicMock()
        mock_orch.run = AsyncMock(return_value=[matching, non_matching])
        mock_orch.close = AsyncMock()
        mock_orch_class.return_value = mock_orch
        result = await run_pipeline(config, options)
    assert len(result.entries) == 1
    assert result.entries[0].tags == ["Womens", "Tops"]


@pytest.mark.asyncio
async def test_run_pipeline_category_filter_prefix_and_single_segment() -> None:
    """Partial path matches longer tag paths; one segment matches anywhere in the list."""
    config = _make_config()
    options = PipelineOptions(
        stores_filter=["TestStore"],
        category="Womens/Bottoms",
        disable_fetch_clothing_items=True,
        debug_dir=Path("/tmp/test_debug"),
    )
    exact = StoreLink(name="TestStore", url="https://test.com/w/b", tags=["Womens", "Bottoms"])
    child = StoreLink(
        name="TestStore",
        url="https://test.com/w/b/j",
        tags=["Womens", "Bottoms", "Jeans"],
    )
    other = StoreLink(name="TestStore", url="https://test.com/m/j", tags=["Mens", "Jeans"])
    with patch("get_store_url_and_tags.app.DiscoveryOrchestrator") as mock_orch_class:
        mock_orch = MagicMock()
        mock_orch.run = AsyncMock(return_value=[exact, child, other])
        mock_orch.close = AsyncMock()
        mock_orch_class.return_value = mock_orch
        result = await run_pipeline(config, options)
    assert len(result.entries) == 2
    urls = {e.url for e in result.entries}
    assert urls == {exact.url, child.url}


@pytest.mark.asyncio
async def test_run_pipeline_category_filter_new_arrivals_segment() -> None:
    config = _make_config()
    options = PipelineOptions(
        stores_filter=["TestStore"],
        category="New Arrivals",
        disable_fetch_clothing_items=True,
        debug_dir=Path("/tmp/test_debug"),
    )
    na_branch = StoreLink(
        name="TestStore",
        url="https://test.com/new/w/bottoms",
        tags=["Womens", "Bottoms", "New Arrivals"],
    )
    no_na = StoreLink(
        name="TestStore",
        url="https://test.com/w/bottoms",
        tags=["Womens", "Bottoms"],
    )
    with patch("get_store_url_and_tags.app.DiscoveryOrchestrator") as mock_orch_class:
        mock_orch = MagicMock()
        mock_orch.run = AsyncMock(return_value=[na_branch, no_na])
        mock_orch.close = AsyncMock()
        mock_orch_class.return_value = mock_orch
        result = await run_pipeline(config, options)
    assert len(result.entries) == 1
    assert result.entries[0].url == na_branch.url


@pytest.mark.asyncio
async def test_run_pipeline_category_no_match_raises() -> None:
    config = _make_config()
    options = PipelineOptions(
        stores_filter=["TestStore"],
        category="Womens/Nonexistent",
        disable_fetch_clothing_items=True,
        debug_dir=Path("/tmp/test_debug"),
    )
    link = StoreLink(name="TestStore", url="https://test.com/cat", tags=["Womens", "Tops"])
    with patch("get_store_url_and_tags.app.DiscoveryOrchestrator") as mock_orch_class:
        mock_orch = MagicMock()
        mock_orch.run = AsyncMock(return_value=[link])
        mock_orch.close = AsyncMock()
        mock_orch_class.return_value = mock_orch
        with pytest.raises(ValueError, match="Category .* not found"):
            await run_pipeline(config, options)


@pytest.mark.asyncio
async def test_run_pipeline_disable_fetch_no_scraping() -> None:
    config = _make_config()
    options = PipelineOptions(
        stores_filter=["TestStore"],
        disable_fetch_clothing_items=True,
        debug_dir=Path("/tmp/test_debug"),
    )
    link = StoreLink(name="TestStore", url="https://test.com/cat", tags=["Womens"])
    with patch("get_store_url_and_tags.app.DiscoveryOrchestrator") as mock_orch_class:
        mock_orch = MagicMock()
        mock_orch.run = AsyncMock(return_value=[link])
        mock_orch.close = AsyncMock()
        mock_orch_class.return_value = mock_orch
        result = await run_pipeline(config, options)
    assert result.products is None


@pytest.mark.asyncio
async def test_run_pipeline_store_in_database_calls_upsert(tmp_path: Path) -> None:
    config = _make_config()
    product = Product(
        store="TestStore",
        item_name="P",
        item_image_links=[],
        item_link="https://test.com/p/1",
        price="$10",
        tags=[],
    )
    options = PipelineOptions(
        stores_filter=["TestStore"],
        disable_fetch_clothing_items=False,
        store_in_database=True,
        debug_dir=tmp_path,
    )
    link = StoreLink(name="TestStore", url="https://test.com/cat", tags=["Womens"])
    with patch("get_store_url_and_tags.app.DiscoveryOrchestrator") as mock_orch_class:
        mock_orch = MagicMock()
        mock_orch.run = AsyncMock(return_value=[link])
        mock_orch.close = AsyncMock()
        mock_orch_class.return_value = mock_orch
        with patch(
            "get_store_url_and_tags.scraping.orchestrator.ScrapingOrchestrator"
        ) as mock_scrape_class:
            mock_scrape = MagicMock()
            mock_scrape.run = AsyncMock(return_value=[product])
            mock_scrape_class.return_value = mock_scrape
            with patch("get_store_url_and_tags.app._get_storage_provider") as mock_get_storage:
                mock_provider = MagicMock()
                mock_provider.upsert_many.return_value = 0
                mock_get_storage.return_value = mock_provider
                await run_pipeline(config, options)
    mock_provider.connect.assert_called_once_with()
    save = mock_scrape_class.call_args.kwargs["save_products"]
    assert save([product]) == []
    mock_provider.upsert_many.assert_called_once_with([product], [])


def _product(store: str, n: int) -> Product:
    return Product(
        store=store,
        item_name=f"Item {store} {n}",
        item_image_links=[],
        item_link=f"https://{store.lower()}.com/p/{n}",
        price="$10",
        tags=[],
    )


async def _run_stale(options: PipelineOptions, links, products, stats=None):
    """Run the pipeline with discovery/scraping/storage mocked; return the mock provider."""
    config = _make_config()
    with patch("get_store_url_and_tags.app.DiscoveryOrchestrator") as mock_orch_class:
        mock_orch = MagicMock()
        mock_orch.run = AsyncMock(return_value=links)
        mock_orch.close = AsyncMock()
        mock_orch_class.return_value = mock_orch
        with patch(
            "get_store_url_and_tags.scraping.orchestrator.ScrapingOrchestrator"
        ) as scrape_cls:
            scrape = MagicMock()
            scrape.run = AsyncMock(return_value=products)
            if stats is not None:
                scrape.store_stats = stats
            scrape_cls.return_value = scrape
            with patch("get_store_url_and_tags.app._get_storage_provider") as mock_get_storage:
                provider = MagicMock()
                provider.delete_items_not_updated_since.return_value = 3
                mock_get_storage.return_value = provider
                await run_pipeline(config, options)
    return provider


@pytest.mark.asyncio
async def test_run_pipeline_delete_stale_items_only_stores_with_products(tmp_path: Path) -> None:
    options = PipelineOptions(
        store_in_database=True,
        delete_stale_items_days=7,
        debug_dir=tmp_path,
    )
    links = [
        StoreLink(name="Alpha", url="https://alpha.com/c", tags=["Womens"]),
        StoreLink(name="Beta", url="https://beta.com/c", tags=["Womens"]),
    ]
    provider = await _run_stale(options, links, [_product("Alpha", 1)])

    provider.delete_items_not_updated_since.assert_called_once()
    assert provider.delete_items_not_updated_since.call_args.kwargs["store_names"] == ["Alpha"]
    cutoff = provider.delete_items_not_updated_since.call_args.args[0]
    delta = datetime.now(UTC) - cutoff
    assert timedelta(days=6, hours=23) < delta < timedelta(days=7, minutes=5)


@pytest.mark.asyncio
async def test_run_pipeline_delete_stale_items_zero_products_keeps_rows(tmp_path: Path) -> None:
    options = PipelineOptions(
        store_in_database=True,
        delete_stale_items_days=7,
        debug_dir=tmp_path,
    )
    links = [StoreLink(name="Beta", url="https://beta.com/c", tags=["Womens"])]
    provider = await _run_stale(options, links, [])

    provider.delete_items_not_updated_since.assert_not_called()


@pytest.mark.asyncio
async def test_run_pipeline_delete_stale_items_respects_stores_filter(tmp_path: Path) -> None:
    options = PipelineOptions(
        stores_filter=["Alpha"],
        store_in_database=True,
        delete_stale_items_days=7,
        debug_dir=tmp_path,
    )
    links = [StoreLink(name="Alpha", url="https://alpha.com/c", tags=["Womens"])]
    provider = await _run_stale(options, links, [_product("Alpha", 1), _product("Gamma", 2)])

    assert provider.delete_items_not_updated_since.call_args.kwargs["store_names"] == ["Alpha"]


@pytest.mark.asyncio
async def test_run_pipeline_delete_stale_items_disabled_fetch_deletes_nothing(
    tmp_path: Path,
) -> None:
    options = PipelineOptions(
        disable_fetch_clothing_items=True,
        store_in_database=True,
        delete_stale_items_days=7,
        debug_dir=tmp_path,
    )
    links = [StoreLink(name="Alpha", url="https://alpha.com/c", tags=["Womens"])]
    provider = await _run_stale(options, links, [_product("Alpha", 1)])

    provider.delete_items_not_updated_since.assert_not_called()


@pytest.mark.asyncio
async def test_run_pipeline_delete_stale_items_requires_store_in_database(
    tmp_path: Path,
) -> None:
    options = PipelineOptions(delete_stale_items_days=7, debug_dir=tmp_path)
    with patch("get_store_url_and_tags.app.DiscoveryOrchestrator") as mock_orch_class:
        with pytest.raises(ValueError, match="--store-in-database"):
            await run_pipeline(_make_config(), options)
    mock_orch_class.assert_not_called()


def _stale_options(tmp_path: Path) -> PipelineOptions:
    return PipelineOptions(store_in_database=True, delete_stale_items_days=7, debug_dir=tmp_path)


def _two_links() -> list[StoreLink]:
    return [
        StoreLink(name="Alpha", url="https://alpha.com/c1", tags=["Womens"]),
        StoreLink(name="Alpha", url="https://alpha.com/c2", tags=["Mens"]),
        StoreLink(name="Beta", url="https://beta.com/c1", tags=["Womens"]),
    ]


@pytest.mark.asyncio
async def test_stale_delete_skips_store_with_stop_reason(tmp_path: Path) -> None:
    from get_store_url_and_tags.summary import ScrapeStats

    stats = {
        "Alpha": ScrapeStats(urls_scraped=2, products=1, stopped_reason="blocked (HTTP 429)"),
        "Beta": ScrapeStats(urls_scraped=1, products=1),
    }
    provider = await _run_stale(
        _stale_options(tmp_path), _two_links(), [_product("Alpha", 1), _product("Beta", 2)], stats
    )
    assert provider.delete_items_not_updated_since.call_args.kwargs["store_names"] == ["Beta"]


@pytest.mark.asyncio
async def test_stale_delete_skips_store_with_fewer_urls_scraped(tmp_path: Path) -> None:
    from get_store_url_and_tags.summary import ScrapeStats

    stats = {
        "Alpha": ScrapeStats(urls_scraped=1, products=1),
        "Beta": ScrapeStats(urls_scraped=1, products=1),
    }
    provider = await _run_stale(
        _stale_options(tmp_path), _two_links(), [_product("Alpha", 1), _product("Beta", 2)], stats
    )
    assert provider.delete_items_not_updated_since.call_args.kwargs["store_names"] == ["Beta"]


@pytest.mark.asyncio
async def test_stale_delete_all_stores_stopped_deletes_nothing(tmp_path: Path) -> None:
    from get_store_url_and_tags.summary import ScrapeStats

    stats = {"Alpha": ScrapeStats(urls_scraped=2, products=1, stopped_reason="budget")}
    provider = await _run_stale(
        _stale_options(tmp_path), _two_links()[:2], [_product("Alpha", 1)], stats
    )
    provider.delete_items_not_updated_since.assert_not_called()


@pytest.mark.asyncio
async def test_run_log_lists_hidden_products_per_store(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    config = _make_config()
    links = [StoreLink(name="Alpha", url="https://alpha.com/c", tags=["Womens"])]
    caplog.set_level(logging.INFO)
    with patch("get_store_url_and_tags.app.DiscoveryOrchestrator") as mock_orch_class:
        mock_orch = MagicMock()
        mock_orch.run = AsyncMock(return_value=links)
        mock_orch.close = AsyncMock()
        mock_orch_class.return_value = mock_orch
        with patch(
            "get_store_url_and_tags.scraping.orchestrator.ScrapingOrchestrator"
        ) as scrape_cls:
            scrape = MagicMock()
            scrape.run = AsyncMock(return_value=[_product("Alpha", 1)])
            scrape_cls.return_value = scrape
            with patch("get_store_url_and_tags.app._get_storage_provider") as mock_get_storage:
                provider = MagicMock()
                provider.hidden_product_counts.return_value = {"Alpha": 90, "Beta": 0}
                mock_get_storage.return_value = provider
                await run_pipeline(
                    config, PipelineOptions(store_in_database=True, debug_dir=tmp_path)
                )
    text = caplog.text
    assert "Hidden products for store 'Alpha': 90" in text
    assert "Beta" not in text


def test_log_hidden_products_survives_a_read_error(caplog: pytest.LogCaptureFixture) -> None:
    from get_store_url_and_tags.app import _log_hidden_products

    with patch("get_store_url_and_tags.app._get_storage_provider") as mock_get_storage:
        mock_get_storage.return_value.hidden_product_counts.side_effect = RuntimeError("down")
        _log_hidden_products(None)
    assert "Could not read the hidden product counts" in caplog.text
