"""Tests for the per-store run summary and exit code."""

import json
import sys
from unittest.mock import patch

import pytest

from get_store_url_and_tags.app import PipelineResult
from get_store_url_and_tags.config import Config, Settings
from get_store_url_and_tags.models import Product, StoreLink
from get_store_url_and_tags.models.store import StoreDefinition
from get_store_url_and_tags.summary import (
    ScrapeStats,
    build_summaries,
    exit_code_for,
    format_summary,
    write_summary_json,
)


def _link(store: str, n: int = 1) -> StoreLink:
    return StoreLink(name=store, url=f"https://{store}.com/c{n}", tags=["Womens"])


def _rows(**kw):
    base = dict(
        store_names=["Good", "Empty"],
        strategies={"Good": "sitemap", "Empty": "navigation"},
        entries=[_link("Good", 1), _link("Good", 2), _link("Empty")],
        scrape_stats={
            "Good": ScrapeStats(urls_scraped=2, products=7, cards_dropped=3),
            "Empty": ScrapeStats(urls_scraped=1, products=0),
        },
        parser_stores=["Good", "Empty"],
    )
    base.update(kw)
    return build_summaries(**base)


def test_one_healthy_one_empty_store_gives_exit_2_and_both_rows() -> None:
    rows = _rows()
    good, empty = rows
    assert (
        good.store,
        good.strategy,
        good.urls_found,
        good.urls_scraped,
        good.products,
        good.cards_dropped,
        good.status,
    ) == ("Good", "sitemap", 2, 2, 7, 3, "ok")
    assert (empty.store, empty.urls_found, empty.products, empty.status) == (
        "Empty",
        1,
        0,
        "no-products",
    )
    assert exit_code_for(rows) == 2


def test_all_healthy_exits_0() -> None:
    rows = _rows(
        entries=[_link("Good"), _link("Empty")],
        scrape_stats={"Good": ScrapeStats(1, 4), "Empty": ScrapeStats(1, 1)},
    )
    assert exit_code_for(rows) == 0


def test_store_with_no_urls_fails() -> None:
    rows = _rows(entries=[_link("Good")], scrape_stats={"Good": ScrapeStats(1, 4)})
    assert rows[1].status == "no-urls"
    assert exit_code_for(rows) == 2


def test_store_without_parser_does_not_fail_the_run() -> None:
    rows = _rows(
        store_names=["Good", "NoParser"],
        entries=[_link("Good"), _link("NoParser")],
        parser_stores=["Good"],
        scrape_stats={"Good": ScrapeStats(1, 4)},
    )
    assert rows[1].status == "no-parser"
    assert rows[1].products is None
    assert exit_code_for(rows) == 0


def test_store_error_fails_and_disabled_store_does_not() -> None:
    rows = _rows(
        store_names=["Boom", "Off"],
        strategies={"Off": "disabled"},
        entries=[_link("Boom")],
        parser_stores=["Boom", "Off"],
        disabled_stores=["Off"],
        scrape_stats={"Boom": ScrapeStats(0, 0, 0, error="timeout")},
    )
    assert [r.status for r in rows] == ["error", "disabled"]
    assert exit_code_for(rows) == 2
    assert exit_code_for(rows[1:]) == 0


def test_discovery_only_run_checks_urls_only() -> None:
    rows = _rows(scrape_stats=None, scraped=False)
    assert [r.status for r in rows] == ["ok", "ok"]
    assert rows[0].products is None
    rows = _rows(scrape_stats=None, scraped=False, entries=[_link("Good")])
    assert rows[1].status == "no-urls"


def test_format_has_one_line_per_store() -> None:
    text = format_summary(_rows())
    lines = text.splitlines()
    assert len(lines) == 4  # title, header, two stores
    assert "no-products" in lines[3] and "sitemap" in lines[2]


def test_write_summary_json(tmp_path) -> None:
    path = tmp_path / "s.json"
    write_summary_json(_rows(), path)
    data = json.loads(path.read_text())
    assert data["exit_code"] == 2
    assert [s["store"] for s in data["stores"]] == ["Good", "Empty"]
    assert data["stores"][0]["products"] == 7


def test_pipeline_result_exit_code_follows_summaries() -> None:
    assert PipelineResult(entries=[], products=None).exit_code == 0
    assert PipelineResult(summaries=_rows()).exit_code == 2


def _run_main(argv, result):
    from get_store_url_and_tags.main import main

    cfg = Config(
        stores=[StoreDefinition(name="Good", homepage="https://g.com", domain="g.com")],
        settings=Settings(),
    )

    async def fake_run(c, o):
        return result

    async def go():
        with patch.object(sys, "argv", ["prog", *argv]):
            with patch("get_store_url_and_tags.main.load_config", return_value=cfg):
                with patch("get_store_url_and_tags.main.run_pipeline", side_effect=fake_run):
                    with patch("get_store_url_and_tags.main.setup_logging"):
                        return await main()

    return go()


@pytest.mark.asyncio
async def test_main_exit_code_2_summary_on_stderr_json_on_stdout(capsys, tmp_path) -> None:
    product = Product(
        store="Good",
        item_name="P",
        item_image_links=[],
        item_link="https://g.com/p",
        price="$1",
        tags=[],
    )
    result = PipelineResult(entries=[], products=[product], summaries=_rows())
    out_path = tmp_path / "sum.json"
    code = await _run_main(["--json", "--summary-json", str(out_path)], result)
    captured = capsys.readouterr()
    assert code == 2
    assert json.loads(captured.out)[0]["item_name"] == "P"  # stdout is only the JSON
    assert "Run summary:" in captured.err and "no-products" in captured.err
    assert json.loads(out_path.read_text())["exit_code"] == 2


@pytest.mark.asyncio
async def test_main_exit_code_0_when_healthy() -> None:
    rows = _rows(
        entries=[_link("Good"), _link("Empty")],
        scrape_stats={"Good": ScrapeStats(1, 4), "Empty": ScrapeStats(1, 1)},
    )
    assert await _run_main([], PipelineResult(summaries=rows)) == 0


@pytest.mark.asyncio
async def test_main_returns_1_when_pipeline_crashes() -> None:
    from get_store_url_and_tags.main import main

    cfg = Config(stores=[], settings=Settings())

    async def boom(c, o):
        raise RuntimeError("x")

    with patch.object(sys, "argv", ["prog"]):
        with patch("get_store_url_and_tags.main.load_config", return_value=cfg):
            with patch("get_store_url_and_tags.main.run_pipeline", side_effect=boom):
                with patch("get_store_url_and_tags.main.setup_logging"):
                    assert await main() == 1


def test_logging_console_handler_uses_stderr(tmp_path) -> None:
    import logging

    from get_store_url_and_tags.utils.logger import setup_logging

    setup_logging(log_file=str(tmp_path / "l.log"))
    streams = [h.stream for h in logging.getLogger().handlers if type(h) is logging.StreamHandler]
    assert streams == [sys.stderr]


def test_blocked_store_fails_the_run_and_keeps_its_counts() -> None:
    stats = ScrapeStats(
        urls_scraped=1,
        products=0,
        pages_fetched=141,
        pages_skipped=3,
        blocks=3,
        stopped_reason="blocked (HTTP 403)",
        blocked=True,
    )
    rows = _rows(
        store_names=["B"], entries=[_link("B")], parser_stores=["B"], scrape_stats={"B": stats}
    )
    assert rows[0].status == "blocked"
    assert (rows[0].pages_fetched, rows[0].pages_skipped, rows[0].blocks) == (141, 3, 3)
    assert exit_code_for(rows) == 2


def test_blocked_beats_no_parser() -> None:
    stats = ScrapeStats(pages_fetched=5, blocks=2, blocked=True)
    rows = _rows(
        store_names=["F"], entries=[_link("F")], parser_stores=[], scrape_stats={"F": stats}
    )
    assert rows[0].status == "blocked"
    assert rows[0].pages_fetched == 5


def test_fallback_store_shows_its_page_count() -> None:
    stats = ScrapeStats(urls_scraped=4, products=0, pages_fetched=7, blocks=0)
    rows = _rows(
        store_names=["F"], entries=[_link("F")], parser_stores=[], scrape_stats={"F": stats}
    )
    assert rows[0].status == "no-parser"
    assert rows[0].pages_fetched == 7 and rows[0].blocks == 0
    assert rows[0].urls_scraped == 4


def test_blocked_store_from_discovery_is_blocked() -> None:
    rows = build_summaries(
        ["D"], {}, [_link("D")], None, ["D"], scraped=False, blocked_stores=["D"]
    )
    assert rows[0].status == "blocked"
