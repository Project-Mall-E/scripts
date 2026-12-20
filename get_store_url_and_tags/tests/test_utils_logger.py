"""Tests for utils.logger."""

import logging
from pathlib import Path

from get_store_url_and_tags.utils.logger import get_logger, setup_logging


def test_get_logger() -> None:
    logger = get_logger("test.name")
    assert isinstance(logger, logging.Logger)
    assert logger.name == "test.name"


def test_setup_logging_with_file(tmp_path: Path) -> None:
    log_file = str(tmp_path / "test.log")
    setup_logging(log_file=log_file, level=logging.DEBUG, include_console=False)
    logger = get_logger("test_setup")
    logger.info("hello")
    assert Path(log_file).exists()
    assert "hello" in Path(log_file).read_text()


def test_setup_logging_include_console() -> None:
    setup_logging(log_file=None, level=logging.INFO, include_console=True)
    logger = get_logger("test_console")
    logger.info("console test")
    # No exception; console handler is added


def test_resolve_log_dir_precedence(monkeypatch) -> None:
    from get_store_url_and_tags.utils.logger import resolve_log_dir

    monkeypatch.delenv("MALL_E_LOG_DIR", raising=False)
    assert resolve_log_dir() == Path("logs")
    monkeypatch.setenv("MALL_E_LOG_DIR", "/from/env")
    assert resolve_log_dir() == Path("/from/env")
    assert resolve_log_dir("/from/arg") == Path("/from/arg")


def test_default_log_file_is_outside_package(tmp_path: Path, monkeypatch) -> None:
    import get_store_url_and_tags

    monkeypatch.setenv("MALL_E_LOG_DIR", str(tmp_path / "envlogs"))
    setup_logging(include_console=False)
    get_logger("x").info("to file")
    files = list((tmp_path / "envlogs").glob("discovery_*.log"))
    assert len(files) == 1
    pkg = Path(get_store_url_and_tags.__file__).parent
    assert pkg not in files[0].parents


def test_console_output_goes_to_stderr_not_stdout(tmp_path: Path, capsys) -> None:
    setup_logging(log_dir=str(tmp_path), level=logging.INFO)
    get_logger("x").info("marker-line")
    out = capsys.readouterr()
    assert "marker-line" in out.err
    assert "marker-line" not in out.out


def test_setup_logging_replaces_handlers(tmp_path: Path) -> None:
    setup_logging(log_dir=str(tmp_path))
    setup_logging(log_dir=str(tmp_path))
    assert len(logging.getLogger().handlers) == 2


def test_verbose_main_emits_debug_from_library_module(tmp_path: Path, capsys) -> None:
    import asyncio
    import sys
    from unittest.mock import patch

    from get_store_url_and_tags.app import PipelineResult
    from get_store_url_and_tags.config import Config, Settings
    from get_store_url_and_tags.main import main
    from get_store_url_and_tags.models.store import StoreDefinition

    cfg = Config(
        stores=[StoreDefinition(name="X", homepage="https://x.com", domain="x.com")],
        settings=Settings(),
    )

    async def fake_run(config, options):
        get_logger("get_store_url_and_tags.discovery.sitemap").debug("debug-from-discovery")
        return PipelineResult(entries=[], products=[])

    argv = ["prog", "-v", "--json", "--log-dir", str(tmp_path)]
    with (
        patch.object(sys, "argv", argv),
        patch("get_store_url_and_tags.main.load_config", return_value=cfg),
        patch("get_store_url_and_tags.main.run_pipeline", side_effect=fake_run),
    ):
        assert asyncio.run(main()) == 0
    cap = capsys.readouterr()
    assert "debug-from-discovery" in cap.err
    assert "debug-from-discovery" not in cap.out


def test_json_stdout_is_valid_json_with_logging(tmp_path: Path, capsys) -> None:
    import asyncio
    import json
    import sys
    from unittest.mock import patch

    from get_store_url_and_tags.app import PipelineResult
    from get_store_url_and_tags.config import Config, Settings
    from get_store_url_and_tags.main import main
    from get_store_url_and_tags.models.store import StoreDefinition

    cfg = Config(
        stores=[StoreDefinition(name="X", homepage="https://x.com", domain="x.com")],
        settings=Settings(),
    )

    async def fake_run(config, options):
        return PipelineResult(entries=[], products=[])

    with (
        patch.object(sys, "argv", ["prog", "--json", "--log-dir", str(tmp_path)]),
        patch("get_store_url_and_tags.main.load_config", return_value=cfg),
        patch("get_store_url_and_tags.main.run_pipeline", side_effect=fake_run),
    ):
        asyncio.run(main())
    cap = capsys.readouterr()
    assert cap.err.strip() != ""
    assert cap.out.strip() == "" or isinstance(json.loads(cap.out), list)
