"""Tests for the save counts, link counts, run facts and stale delete reasons."""

import asyncio
import json
import logging
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from get_store_url_and_tags.app import PipelineResult, _delete_stale_for_refreshed_stores
from get_store_url_and_tags.config import Config, Settings
from get_store_url_and_tags.models import Product, StoreLink
from get_store_url_and_tags.scraping.orchestrator import (
    ScrapingOrchestrator,
    _count_links,
    _StoreSaver,
)
from get_store_url_and_tags.summary import (
    ScrapeStats,
    build_summaries,
    format_summary,
    git_commit,
    write_summary_json,
)


def _product(link: str | None, price: str = "$1", store: str = "A") -> Product:
    return Product(
        store=store, item_name="P", item_image_links=[], item_link=link, price=price, tags=[]
    )


def _saver(rejected: set) -> _StoreSaver:
    return _StoreSaver(
        "A",
        lambda batch: [p for p in batch if p.item_link in rejected],
        asyncio.Lock(),
        MagicMock(),
    )


@pytest.mark.asyncio
async def test_saver_counts_each_product_once() -> None:
    rejected = {"https://a.com/3", None}
    saver = _saver(rejected)
    products = [_product(f"https://a.com/{n}") for n in (1, 2, 3)]
    await saver.save(products)
    # 1 changes and is saved again; 2 changes and now fails; 4 is new; one has no link
    rejected.add("https://a.com/2")
    await saver.save(
        [
            _product("https://a.com/1", "$2"),
            _product("https://a.com/2", "$2"),
            products[2],
            _product("https://a.com/4"),
            _product(None),
        ],
        last=True,
    )
    await saver.retry()
    assert saver.counts() == (2, 3)  # saved 1 and 4; failed 2, 3 and the one with no link


class _Scraper:
    def __init__(self, products):
        self.products = products

    async def scrape(self, page, url, tags, **kwargs):
        if url.endswith("boom"):
            raise RuntimeError("boom")
        return self.products

    def style_group_id(self, product):
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize("last_page", ["c2", "boom"])
async def test_orchestrator_fills_store_stats(last_page: str) -> None:
    products = [_product(f"https://a.com/p?c={n}") for n in range(5)]
    pool = MagicMock()
    orch = ScrapingOrchestrator(
        pool=pool,
        guard=None,
        settings=Settings(save_every_category_urls=1, store_start_jitter_seconds=0),
        save_products=lambda batch: batch[:1],
    )
    orch.robots_checker = MagicMock()
    links = [StoreLink("A", f"https://a.com/{p}", ["Womens"]) for p in ("c1", last_page)]
    with patch(
        "get_store_url_and_tags.scraping.orchestrator.get_scraper_for_store",
        return_value=_Scraper(products),
    ):
        await orch.run(links)
    stats = orch.store_stats["A"]
    assert stats.saved + stats.save_failed == 5 and stats.save_failed >= 1
    assert (stats.distinct_links, stats.distinct_links_no_query) == (5, 1)


@pytest.mark.parametrize("variants,warns", [(3, False), (4, True)])
def test_link_warning_needs_more_than_three_per_link(variants, warns, caplog) -> None:
    stats = ScrapeStats()
    _count_links("A", [_product(f"https://a.com/p/?c={n}#x") for n in range(variants)], stats)
    assert (stats.distinct_links, stats.distinct_links_no_query) == (variants, 1)
    assert ("without the query part" in caplog.text) is warns


def _rows(storing: bool):
    return build_summaries(
        ["A"],
        {},
        [StoreLink("A", "https://a.com/c", [])],
        {"A": ScrapeStats(1, 9, saved=7, save_failed=2, distinct_links=9)},
        ["A"],
        storing=storing,
    )


def test_table_and_json_show_save_counts(tmp_path: Path) -> None:
    lines = format_summary(_rows(True)).splitlines()
    assert "Saved  Save failed" in lines[1] and "7      2" in lines[2]
    path = tmp_path / "s.json"
    write_summary_json(_rows(True), path, run={"commit": None})
    data = json.loads(path.read_text())
    store = data["stores"][0]
    assert (store["saved"], store["save_failed"], store["distinct_links"]) == (7, 2, 9)
    assert data["run"] == {"commit": None}
    assert (_rows(False)[0].saved, _rows(False)[0].save_failed) == (None, None)


def test_git_commit(tmp_path: Path) -> None:
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
        cwd=Path(__file__).parent,
    ).stdout.strip()
    assert git_commit() == head
    assert git_commit(tmp_path) is None
    with patch("subprocess.run", side_effect=FileNotFoundError("git")):
        assert git_commit() is None


@pytest.mark.asyncio
async def test_main_writes_run_facts_without_environment_values(tmp_path: Path) -> None:
    from get_store_url_and_tags.main import main

    out = tmp_path / "s.json"
    argv = ["prog", "--store-in-database", "--stores", "A", "--summary-json", str(out)]

    async def fake_run(config, options):
        assert options.delete_stale_items_days == 9
        return PipelineResult(summaries=_rows(True))

    with (
        patch.object(sys, "argv", argv),
        patch.dict("os.environ", {"DELETE_STALE_ITEMS_DAYS": "9"}),
        patch("get_store_url_and_tags.main.load_config", return_value=Config([], Settings())),
        patch("get_store_url_and_tags.main.run_pipeline", side_effect=fake_run),
        patch("get_store_url_and_tags.main.setup_logging"),
    ):
        await main()
    run = json.loads(out.read_text())["run"]
    assert run["commit"] == git_commit()
    assert run["started_at"] <= run["ended_at"]
    assert run["options"]["stores"] == "A" and run["options"]["store_in_database"] is True
    assert run["options"]["summary_json"] == str(out)
    assert run["options"]["delete_stale_items"] is None


@pytest.mark.parametrize(
    "stats,products,expected,absent",
    [
        (ScrapeStats(1, 1, stopped_reason="budget"), 1, "stopped part way (budget)", "0 products"),
        (ScrapeStats(1, 0, stopped_reason="blocked"), 0, "was stopped (blocked)", "part way"),
        (ScrapeStats(1, 0, error="timeout"), 0, "its scrape failed (timeout)", "0 products"),
        (ScrapeStats(1, 0), 0, "it produced 0 products in this run.", "stopped"),
    ],
)
def test_stale_delete_names_the_reason(stats, products, expected, absent, caplog) -> None:
    caplog.set_level(logging.INFO)
    _delete_stale_for_refreshed_stores(
        7,
        [_product("https://a.com/p")] * products,
        ["A"],
        [StoreLink("A", "https://a.com/c", [])],
        scrape_stats={"A": stats},
    )
    store_lines = [m for m in caplog.messages if "for store 'A'" in m]
    assert len(store_lines) == 1
    assert expected in store_lines[0] and absent not in store_lines[0]
    assert "no store was fully refreshed" in caplog.text
