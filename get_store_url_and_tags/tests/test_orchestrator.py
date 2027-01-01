"""Tests for orchestrator."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from get_store_url_and_tags.config import Config, Settings, load_config
from get_store_url_and_tags.models import DiscoveredURL, StoreLink
from get_store_url_and_tags.models.store import StoreDefinition
from get_store_url_and_tags.orchestrator import DiscoveryOrchestrator


def _make_config() -> Config:
    store = StoreDefinition(
        name="TestStore",
        homepage="https://www.teststore.com",
        domain="teststore.com",
        discovery_strategy="auto",
    )
    settings = Settings(rate_limit_seconds=1.0, request_timeout_seconds=10.0)
    return Config(stores=[store], settings=settings)


@pytest.mark.asyncio
async def test_run_returns_entries_from_pipeline() -> None:
    config = _make_config()
    expected_link = StoreLink(
        name="TestStore",
        url="https://www.teststore.com/womens/tops",
        tags=["Womens", "Tops"],
    )
    with patch.object(
        DiscoveryOrchestrator, "_discover_store", new_callable=AsyncMock
    ) as mock_discover:
        mock_discover.return_value = [
            DiscoveredURL(
                url=expected_link.url,
                store_name=expected_link.name,
                nav_text="Tops",
                discovery_method="sitemap",
            )
        ]
        with patch(
            "get_store_url_and_tags.orchestrator.pipeline_process", new_callable=AsyncMock
        ) as mock_pipeline:
            mock_pipeline.return_value = [expected_link]
            orch = DiscoveryOrchestrator(config=config)
            orch._sitemap_discovery.close = AsyncMock()
            orch._nav_discovery.close = AsyncMock()
            orch._link_discovery.close = AsyncMock()
            entries = await orch.run(stores=None)
            await orch.close()
    assert len(entries) == 1
    assert entries[0].url == expected_link.url
    assert entries[0].tags == expected_link.tags
    mock_discover.assert_called()
    mock_pipeline.assert_called_once()


@pytest.mark.asyncio
async def test_run_stores_filter() -> None:
    config = _make_config()
    with patch.object(
        DiscoveryOrchestrator, "_discover_store", new_callable=AsyncMock, return_value=[]
    ):
        with patch(
            "get_store_url_and_tags.orchestrator.pipeline_process",
            new_callable=AsyncMock,
            return_value=[],
        ):
            orch = DiscoveryOrchestrator(config=config)
            orch._sitemap_discovery.close = AsyncMock()
            orch._nav_discovery.close = AsyncMock()
            orch._link_discovery.close = AsyncMock()
            entries = await orch.run(stores=["TestStore"])
            await orch.close()
    assert entries == []


@pytest.mark.asyncio
async def test_run_empty_stores_list() -> None:
    config = _make_config()
    orch = DiscoveryOrchestrator(config=config)
    orch._sitemap_discovery.close = AsyncMock()
    orch._nav_discovery.close = AsyncMock()
    orch._link_discovery.close = AsyncMock()
    entries = await orch.run(stores=["NonExistentStore"])
    await orch.close()
    assert entries == []


@pytest.mark.asyncio
async def test_discover_store_sitemap_strategy_returns_early() -> None:
    store = StoreDefinition(
        name="S",
        homepage="https://s.com",
        domain="s.com",
        discovery_strategy="sitemap",
    )
    config = Config(stores=[store], settings=Settings())
    orch = DiscoveryOrchestrator(config=config)
    orch._sitemap_discovery.discover = AsyncMock(
        return_value=[
            DiscoveredURL(url="https://s.com/cat", store_name="S", discovery_method="sitemap")
        ]
    )
    orch._nav_discovery.discover = AsyncMock()
    orch._link_discovery.discover = AsyncMock()
    result = await orch._discover_store(store)
    assert len(result) == 1
    orch._sitemap_discovery.discover.assert_called_once()
    orch._nav_discovery.discover.assert_not_called()
    orch._link_discovery.discover.assert_not_called()


def _orch_with_empty_strategies(store: StoreDefinition) -> DiscoveryOrchestrator:
    orch = DiscoveryOrchestrator(config=Config(stores=[store], settings=Settings()))
    orch._sitemap_discovery.discover = AsyncMock(return_value=[])
    orch._nav_discovery.discover = AsyncMock(return_value=[])
    orch._link_discovery.discover = AsyncMock(return_value=[])
    return orch


@pytest.mark.asyncio
async def test_discover_store_uses_seed_urls_when_strategies_find_nothing() -> None:
    store = StoreDefinition(
        name="S",
        homepage="https://s.com",
        domain="s.com",
        seed_urls=["https://s.com/shop/a", "https://s.com/shop/b"],
    )
    result = await _orch_with_empty_strategies(store)._discover_store(store)
    assert [u.url for u in result] == ["https://s.com/shop/a", "https://s.com/shop/b"]
    assert all(u.discovery_method == "seed" and u.store_name == "S" for u in result)


@pytest.mark.asyncio
async def test_seed_strategy_reads_the_list_without_running_discovery() -> None:
    store = StoreDefinition(
        name="S",
        homepage="https://s.com",
        domain="s.com",
        discovery_strategy="seed",
        seed_urls=["https://s.com/shop/c"],
    )
    orch = _orch_with_empty_strategies(store)
    result = await orch._discover_store(store)
    assert [u.url for u in result] == ["https://s.com/shop/c"]
    orch._sitemap_discovery.discover.assert_not_called()
    orch._nav_discovery.discover.assert_not_called()
    orch._link_discovery.discover.assert_not_called()


@pytest.mark.asyncio
async def test_discover_store_zero_urls_logs_warning_naming_strategies(caplog) -> None:
    store = StoreDefinition(name="Zero", homepage="https://z.com", domain="z.com")
    with caplog.at_level("WARNING"):
        result = await _orch_with_empty_strategies(store)._discover_store(store)
    assert result == []
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert any("Zero" in m and "sitemap, navigation, links" in m for m in warnings)


@pytest.mark.asyncio
async def test_discover_store_disabled_is_skipped_with_one_log_line(caplog) -> None:
    store = StoreDefinition(
        name="Off",
        homepage="https://o.com",
        domain="o.com",
        disabled_reason="blocks bots",
    )
    orch = _orch_with_empty_strategies(store)
    with caplog.at_level("INFO"):
        result = await orch._discover_store(store)
    assert result == []
    orch._sitemap_discovery.discover.assert_not_called()
    msgs = [r.getMessage() for r in caplog.records if "Off" in r.getMessage()]
    assert len(msgs) == 1 and "blocks bots" in msgs[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["Loft", "Coach", "Aritzia", "Reformation"])
async def test_blocked_store_in_shipped_config_loads_nothing(name: str) -> None:
    store = next(s for s in load_config().stores if s.name == name)
    orch = _orch_with_empty_strategies(store)
    orch.robots_checker.refusal = AsyncMock(return_value=None)

    assert await orch._discover_store(store) == []

    assert store.disabled_reason
    orch.robots_checker.refusal.assert_not_called()
    orch._sitemap_discovery.discover.assert_not_called()
    orch._nav_discovery.discover.assert_not_called()
    orch._link_discovery.discover.assert_not_called()


def _stores(n: int) -> list[StoreDefinition]:
    return [
        StoreDefinition(
            name=f"S{i}",
            homepage=f"https://s{i}.com",
            domain=f"s{i}.com",
            discovery_strategy="auto",
        )
        for i in range(n)
    ]


@pytest.mark.asyncio
async def test_parallel_discovery_waits_inside_jitter_range_per_store() -> None:
    config = Config(stores=_stores(4), settings=Settings(store_start_jitter_seconds=50.0))
    waits: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        waits.append(seconds)

    orch = DiscoveryOrchestrator(config=config, pool=AsyncMock(), sleep=fake_sleep)
    orch._discover_fresh = AsyncMock(return_value=[])
    with patch("get_store_url_and_tags.orchestrator.pipeline_process", new_callable=AsyncMock) as p:
        p.return_value = []
        await orch.run()
    assert len(waits) == 4
    assert all(0.0 <= w <= 50.0 for w in waits)
    assert len(set(waits)) > 1  # the stores do not all wait the same time


@pytest.mark.asyncio
async def test_parallel_discovery_of_one_store_does_not_wait() -> None:
    config = Config(stores=_stores(2), settings=Settings(store_start_jitter_seconds=50.0))
    sleep = AsyncMock()
    orch = DiscoveryOrchestrator(config=config, pool=AsyncMock(), sleep=sleep)
    orch._discover_fresh = AsyncMock(return_value=[])
    with patch("get_store_url_and_tags.orchestrator.pipeline_process", new_callable=AsyncMock) as p:
        p.return_value = []
        await orch.run(stores=["S1"])
    sleep.assert_not_called()
    orch._discover_fresh.assert_called_once()


@pytest.mark.asyncio
async def test_sequential_discovery_does_not_wait() -> None:
    config = Config(stores=_stores(3), settings=Settings(store_start_jitter_seconds=50.0))
    sleep = AsyncMock()
    orch = DiscoveryOrchestrator(config=config, pool=AsyncMock(), sleep=sleep)
    orch._discover_fresh = AsyncMock(return_value=[])
    with patch("get_store_url_and_tags.orchestrator.pipeline_process", new_callable=AsyncMock) as p:
        p.return_value = []
        await orch.run(sequential=True)
    sleep.assert_not_called()
    assert orch._discover_fresh.call_count == 3


@pytest.mark.asyncio
async def test_parallel_discovery_runs_at_most_max_concurrent_stores() -> None:
    import asyncio

    config = Config(
        stores=_stores(6),
        settings=Settings(store_start_jitter_seconds=0.0, max_concurrent_stores=2),
    )
    running = peak = 0

    async def fake_discover(store):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        running -= 1
        return []

    orch = DiscoveryOrchestrator(config=config, pool=AsyncMock())
    orch._discover_fresh = fake_discover
    with patch("get_store_url_and_tags.orchestrator.pipeline_process", new_callable=AsyncMock) as p:
        p.return_value = []
        await orch.run()
    assert peak == 2


def _sitemap_urls(*paths: str) -> list[DiscoveredURL]:
    return [
        DiscoveredURL(
            url=f"https://www.teststore.com/{p}", store_name="TestStore", discovery_method="sitemap"
        )
        for p in paths
    ]


async def _discover_with_list(
    allow_list: list[str], found: list[DiscoveredURL]
) -> list[DiscoveredURL]:
    config = _make_config()
    config.stores[0].category_allow_list = allow_list
    orch = DiscoveryOrchestrator(config=config)
    with patch.object(DiscoveryOrchestrator, "_discover_all", AsyncMock(return_value=found)):
        return await orch._discover_store(config.stores[0])


async def test_allow_list_keeps_only_listed_urls() -> None:
    kept = await _discover_with_list(
        ["https://www.teststore.com/womens/", "https://www.teststore.com/mens"],
        _sitemap_urls("womens", "womens-sale", "mens"),
    )
    assert [u.url for u in kept] == [
        "https://www.teststore.com/womens",
        "https://www.teststore.com/mens",
    ]


async def test_allow_list_reads_the_listed_url_not_the_menu_link() -> None:
    kept = await _discover_with_list(
        ["https://www.teststore.com/womens"], _sitemap_urls("womens?ICID=TN_W")
    )
    assert [u.url for u in kept] == ["https://www.teststore.com/womens"]


async def test_allow_list_logs_a_missing_url_and_goes_on(caplog) -> None:
    kept = await _discover_with_list(
        ["https://www.teststore.com/womens", "https://www.teststore.com/gone"],
        _sitemap_urls("womens", "new"),
    )
    assert [u.url for u in kept] == ["https://www.teststore.com/womens"]
    assert "not in the discovered URLs: https://www.teststore.com/gone" in caplog.text


async def test_store_without_allow_list_keeps_every_url() -> None:
    found = _sitemap_urls("womens", "new")
    assert await _discover_with_list([], found) == found


async def test_cancelled_discovery_task_keeps_the_other_stores(caplog) -> None:
    first, second = _stores(2)
    config = Config(stores=[first, second], settings=Settings(store_start_jitter_seconds=0.0))
    orch = DiscoveryOrchestrator(config=config)
    found = DiscoveredURL(url="https://b.com/womens", store_name=second.name)

    async def discover(store):
        if store.name == first.name:
            raise asyncio.CancelledError
        return [found]

    orch._discover_store = discover
    with patch(
        "get_store_url_and_tags.orchestrator.pipeline_process", new_callable=AsyncMock
    ) as pipeline:
        pipeline.return_value = []
        await orch.run()

    assert pipeline.call_args.args[0] == [found]
    assert f"[{first.name}] Discovery failed: CancelledError" in caplog.text
