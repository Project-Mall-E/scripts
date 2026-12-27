"""A store whose robots.txt answers 401 or 403, from discovery to the run summary."""

from unittest.mock import AsyncMock, patch

import pytest

from get_store_url_and_tags.app import PipelineOptions, run_pipeline
from get_store_url_and_tags.config import Config, Settings, load_config, save_config
from get_store_url_and_tags.discovery.sitemap import SitemapDiscovery
from get_store_url_and_tags.filters.robots_checker import RobotsChecker
from get_store_url_and_tags.models import DiscoveredURL, StoreDefinition
from get_store_url_and_tags.summary import format_summary

# conftest keeps other tests off the network by replacing this; these tests need the real one
_REAL_REFUSAL = RobotsChecker.refusal


def _store(**kwargs) -> StoreDefinition:
    return StoreDefinition(
        name="Shop",
        homepage="https://www.shop.test/",
        domain="shop.test",
        discovery_strategy="sitemap",
        **kwargs,
    )


async def _run(store: StoreDefinition, statuses: dict[str, int], urls: list[str], tmp_path):
    """Run discovery only. statuses is the robots.txt answer per host."""

    async def fetch_once(self, robots_url: str):
        host = self._get_domain(robots_url)
        status = statuses[host]
        return self._refused(robots_url, status) if status in (401, 403) else None

    found = [DiscoveredURL(url=u, store_name="Shop", discovery_method="sitemap") for u in urls]
    discover = AsyncMock(return_value=found)
    with (
        patch.object(RobotsChecker, "refusal", _REAL_REFUSAL),
        patch.object(RobotsChecker, "_fetch_once", fetch_once),
        patch.object(SitemapDiscovery, "discover", discover),
    ):
        result = await run_pipeline(
            Config(stores=[store], settings=Settings()),
            PipelineOptions(disable_fetch_clothing_items=True, debug_dir=tmp_path),
        )
    return result, discover


@pytest.mark.parametrize("status", [401, 403])
async def test_refused_store_loads_nothing_and_the_summary_says_why(status, tmp_path) -> None:
    result, discover = await _run(
        _store(), {"www.shop.test": status}, ["https://www.shop.test/womens/tops"], tmp_path
    )
    discover.assert_not_called()
    assert result.entries == []
    (row,) = result.summaries
    assert row.status == "blocked"
    assert row.stopped_reason == f"robots.txt for www.shop.test answered HTTP {status}"
    assert f"Shop stopped early: {row.stopped_reason}" in format_summary(result.summaries)
    assert result.exit_code == 2


async def test_store_with_rules_read_by_hand_runs_after_a_403(tmp_path) -> None:
    url = "https://www.shop.test/womens/tops"
    result, _ = await _run(
        _store(robots_read_by_hand=True), {"www.shop.test": 403}, [url], tmp_path
    )
    assert [e.url for e in result.entries] == [url]
    assert result.summaries[0].status != "blocked"


async def test_refusal_on_a_second_host_of_the_store_blocks_the_store(tmp_path) -> None:
    result, _ = await _run(
        _store(extra_domains=["shop2.test"]),
        {"www.shop.test": 404, "www.shop2.test": 403},
        ["https://www.shop.test/womens/tops", "https://www.shop2.test/womens/jeans"],
        tmp_path,
    )
    assert result.entries == []
    assert result.summaries[0].status == "blocked"
    assert "www.shop2.test" in result.summaries[0].stopped_reason


def test_setting_is_loaded_saved_and_only_true_counts(tmp_path) -> None:
    path = tmp_path / "stores.json"
    path.write_text(
        '{"stores": [{"name": "A", "homepage": "https://a.test/", "domain": "a.test",'
        ' "robots_read_by_hand": true}, {"name": "B", "homepage": "https://b.test/",'
        ' "domain": "b.test", "robots_read_by_hand": "false"}]}'
    )
    config = load_config(str(path))
    assert config.robots_read_by_hand == ["a.test"]
    save_config(config, str(path))
    assert load_config(str(path)).robots_read_by_hand == ["a.test"]


def test_the_stores_with_the_setting() -> None:
    assert sorted(load_config().robots_read_by_hand) == [
        "aritzia.com",
        "carhartt.com",
        "garageclothing.com",
    ]
