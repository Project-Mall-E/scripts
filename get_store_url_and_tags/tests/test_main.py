"""Tests for main."""

import os
import sys
from unittest.mock import patch

import pytest

from get_store_url_and_tags.main import args_to_options, parse_args


def test_parse_args_defaults() -> None:
    with patch.object(sys, "argv", ["get_store_url_and_tags"]):
        args = parse_args()
    assert args.stores is None
    assert args.config is None
    assert args.headless == "true"
    assert args.sequential is False
    assert args.json is False
    assert args.delete_stale_items is None


def test_parse_args_delete_stale_items() -> None:
    with patch.object(sys, "argv", ["get_store_url_and_tags", "--delete-stale-items", "14"]):
        args = parse_args()
    assert args.delete_stale_items == 14


def test_parse_args_delete_stale_items_positive_required() -> None:
    with patch.object(sys, "argv", ["get_store_url_and_tags", "--delete-stale-items", "0"]):
        with pytest.raises(SystemExit):
            parse_args()


def test_parse_args_stores_and_config() -> None:
    with patch.object(
        sys,
        "argv",
        [
            "get_store_url_and_tags",
            "--stores",
            "Abercrombie,AmericanEagle",
            "--config",
            "/path/to/stores.json",
        ],
    ):
        args = parse_args()
    assert args.stores == "Abercrombie,AmericanEagle"
    assert args.config == "/path/to/stores.json"


def test_parse_args_headless_false() -> None:
    with patch.object(sys, "argv", ["get_store_url_and_tags", "--headless", "false"]):
        args = parse_args()
    assert args.headless == "false"


def test_parse_args_sequential_and_dump() -> None:
    with patch.object(
        sys,
        "argv",
        [
            "get_store_url_and_tags",
            "--sequential",
            "--dump-store-urls",
            "--disable-fetch-clothing-items",
        ],
    ):
        args = parse_args()
    assert args.sequential is True
    assert args.dump_store_urls is True
    assert args.disable_fetch_clothing_items is True


def test_args_to_options_defaults() -> None:
    with patch.object(sys, "argv", ["get_store_url_and_tags"]):
        args = parse_args()
    opts = args_to_options(args)
    assert opts.stores_filter is None
    assert opts.headless is True
    assert opts.dump_urls is False
    assert opts.sequential is False
    assert opts.delete_stale_items_days is None


def test_args_to_options_delete_stale_items() -> None:
    with patch.object(sys, "argv", ["get_store_url_and_tags", "--delete-stale-items", "30"]):
        args = parse_args()
    opts = args_to_options(args)
    assert opts.delete_stale_items_days == 30


def test_args_to_options_stores_filter() -> None:
    with patch.object(sys, "argv", ["get_store_url_and_tags", "--stores", "A, B"]):
        args = parse_args()
    opts = args_to_options(args)
    assert opts.stores_filter == ["A", "B"]


def test_args_to_options_headless_false() -> None:
    with patch.object(sys, "argv", ["get_store_url_and_tags", "--headless", "false"]):
        args = parse_args()
    opts = args_to_options(args)
    assert opts.headless is False


@pytest.mark.asyncio
async def test_main_success() -> None:
    from get_store_url_and_tags.main import main

    with patch.object(sys, "argv", ["get_store_url_and_tags", "--stores", "X"]):
        with patch("get_store_url_and_tags.main.load_config") as mock_load:
            from get_store_url_and_tags.config import Config, Settings
            from get_store_url_and_tags.models.store import StoreDefinition

            mock_load.return_value = Config(
                stores=[StoreDefinition(name="X", homepage="https://x.com", domain="x.com")],
                settings=Settings(),
            )

            async def run_mock(c, o):
                from get_store_url_and_tags.app import PipelineResult

                return PipelineResult(entries=[], products=None)

            with patch("get_store_url_and_tags.main.run_pipeline", side_effect=run_mock):
                with patch("get_store_url_and_tags.main.setup_logging"):
                    exit_code = await main()
    assert exit_code == 0


@pytest.mark.asyncio
async def test_main_config_not_found() -> None:
    from get_store_url_and_tags.main import main

    with patch.object(sys, "argv", ["get_store_url_and_tags"]):
        with patch(
            "get_store_url_and_tags.main.load_config", side_effect=FileNotFoundError("no file")
        ):
            with patch("get_store_url_and_tags.main.setup_logging"):
                exit_code = await main()
    assert exit_code == 1


@pytest.mark.asyncio
async def test_main_delete_stale_from_env() -> None:
    from get_store_url_and_tags.app import PipelineResult
    from get_store_url_and_tags.config import Config, Settings
    from get_store_url_and_tags.main import main
    from get_store_url_and_tags.models.store import StoreDefinition

    captured: dict = {}

    async def capture_run(_c, opts):
        captured["delete_stale_items_days"] = opts.delete_stale_items_days
        return PipelineResult(entries=[], products=None)

    with patch.dict(os.environ, {"DELETE_STALE_ITEMS_DAYS": "10"}, clear=False):
        with patch.object(sys, "argv", ["get_store_url_and_tags", "--store-in-database"]):
            with patch("get_store_url_and_tags.main.load_config") as mock_load:
                mock_load.return_value = Config(
                    stores=[StoreDefinition(name="X", homepage="https://x.com", domain="x.com")],
                    settings=Settings(),
                )
                with patch("get_store_url_and_tags.main.run_pipeline", side_effect=capture_run):
                    with patch("get_store_url_and_tags.main.setup_logging"):
                        exit_code = await main()
    assert exit_code == 0
    assert captured["delete_stale_items_days"] == 10


@pytest.mark.asyncio
async def test_main_delete_stale_cli_overrides_env() -> None:
    from get_store_url_and_tags.app import PipelineResult
    from get_store_url_and_tags.config import Config, Settings
    from get_store_url_and_tags.main import main
    from get_store_url_and_tags.models.store import StoreDefinition

    captured: dict = {}

    async def capture_run(_c, opts):
        captured["delete_stale_items_days"] = opts.delete_stale_items_days
        return PipelineResult(entries=[], products=None)

    with patch.dict(os.environ, {"DELETE_STALE_ITEMS_DAYS": "10"}, clear=False):
        with patch.object(
            sys,
            "argv",
            ["get_store_url_and_tags", "--store-in-database", "--delete-stale-items", "3"],
        ):
            with patch("get_store_url_and_tags.main.load_config") as mock_load:
                mock_load.return_value = Config(
                    stores=[StoreDefinition(name="X", homepage="https://x.com", domain="x.com")],
                    settings=Settings(),
                )
                with patch("get_store_url_and_tags.main.run_pipeline", side_effect=capture_run):
                    with patch("get_store_url_and_tags.main.setup_logging"):
                        exit_code = await main()
    assert exit_code == 0
    assert captured["delete_stale_items_days"] == 3


@pytest.mark.asyncio
async def test_main_invalid_delete_stale_env() -> None:
    from get_store_url_and_tags.config import Config, Settings
    from get_store_url_and_tags.main import main
    from get_store_url_and_tags.models.store import StoreDefinition

    with patch.dict(os.environ, {"DELETE_STALE_ITEMS_DAYS": "0"}, clear=False):
        with patch.object(sys, "argv", ["get_store_url_and_tags"]):
            with patch("get_store_url_and_tags.main.load_config") as mock_load:
                mock_load.return_value = Config(
                    stores=[StoreDefinition(name="X", homepage="https://x.com", domain="x.com")],
                    settings=Settings(),
                )
                with patch("get_store_url_and_tags.main.run_pipeline"):
                    with patch("get_store_url_and_tags.main.setup_logging"):
                        exit_code = await main()
    assert exit_code == 1


@pytest.mark.asyncio
async def test_main_value_error() -> None:
    from get_store_url_and_tags.config import Config, Settings
    from get_store_url_and_tags.main import main
    from get_store_url_and_tags.models.store import StoreDefinition

    with patch.object(sys, "argv", ["get_store_url_and_tags"]):
        with patch("get_store_url_and_tags.main.load_config") as mock_load:
            mock_load.return_value = Config(
                stores=[StoreDefinition(name="X", homepage="https://x.com", domain="x.com")],
                settings=Settings(),
            )

            async def run_raise(c, o):
                raise ValueError("category not found")

            with patch("get_store_url_and_tags.main.run_pipeline", side_effect=run_raise):
                with patch("get_store_url_and_tags.main.setup_logging"):
                    exit_code = await main()
    assert exit_code == 1


@pytest.mark.asyncio
async def test_main_delete_stale_without_store_in_database_exits_nonzero() -> None:
    from get_store_url_and_tags.config import Config, Settings
    from get_store_url_and_tags.main import main
    from get_store_url_and_tags.models.store import StoreDefinition

    with patch.object(sys, "argv", ["get_store_url_and_tags", "--delete-stale-items", "5"]):
        with patch("get_store_url_and_tags.main.load_config") as mock_load:
            mock_load.return_value = Config(
                stores=[StoreDefinition(name="X", homepage="https://x.com", domain="x.com")],
                settings=Settings(),
            )
            with patch("get_store_url_and_tags.main.run_pipeline") as mock_run:
                with patch("get_store_url_and_tags.main.setup_logging"):
                    exit_code = await main()
    assert exit_code == 1
    mock_run.assert_not_called()


@pytest.mark.asyncio
async def test_main_delete_stale_env_without_store_in_database_exits_nonzero() -> None:
    from get_store_url_and_tags.config import Config, Settings
    from get_store_url_and_tags.main import main
    from get_store_url_and_tags.models.store import StoreDefinition

    with patch.dict(os.environ, {"DELETE_STALE_ITEMS_DAYS": "10"}, clear=False):
        with patch.object(sys, "argv", ["get_store_url_and_tags"]):
            with patch("get_store_url_and_tags.main.load_config") as mock_load:
                mock_load.return_value = Config(
                    stores=[StoreDefinition(name="X", homepage="https://x.com", domain="x.com")],
                    settings=Settings(),
                )
                with patch("get_store_url_and_tags.main.run_pipeline") as mock_run:
                    with patch("get_store_url_and_tags.main.setup_logging"):
                        exit_code = await main()
    assert exit_code == 1
    mock_run.assert_not_called()


@pytest.mark.parametrize("value", ["0", "-1"])
def test_parse_args_max_urls_per_shop_rejects_non_positive(value: str) -> None:
    with patch.object(sys, "argv", ["get_store_url_and_tags", "--max-urls-per-shop", value]):
        with pytest.raises(SystemExit) as exc:
            parse_args()
    assert exc.value.code == 2


def test_parse_args_max_urls_per_shop_accepts_positive() -> None:
    with patch.object(sys, "argv", ["get_store_url_and_tags", "--max-urls-per-shop", "3"]):
        assert parse_args().max_urls_per_shop == 3


def test_run_handles_keyboard_interrupt_with_exit_130() -> None:
    from get_store_url_and_tags import main as main_module

    def raise_interrupt(coro):
        coro.close()
        raise KeyboardInterrupt

    with patch.object(main_module.asyncio, "run", side_effect=raise_interrupt):
        with pytest.raises(SystemExit) as exc:
            main_module.run()
    assert exc.value.code == 130


def test_parse_check_store_args() -> None:
    from get_store_url_and_tags.main import parse_check_store_args

    args = parse_check_store_args(["Abercrombie", "--save-fixture"])
    assert args.store == "Abercrombie"
    assert args.save_fixture is True
    assert args.headless == "true"


async def test_check_store_main_unknown_store_exits_1(capsys, monkeypatch) -> None:
    from get_store_url_and_tags import main as main_mod
    from get_store_url_and_tags.main import check_store_main

    monkeypatch.setattr(main_mod, "setup_logging", lambda **kw: None)

    assert await check_store_main(["NoSuchStore"]) == 1
    assert "Unknown store" in capsys.readouterr().err


def test_enrich_pdp_flags_reach_the_options(monkeypatch):
    from get_store_url_and_tags import main

    monkeypatch.setattr("sys.argv", ["prog", "--enrich-pdp", "--pdp-refresh-days", "9"])
    options = main.args_to_options(main.parse_args())
    assert options.enrich_pdp is True and options.pdp_refresh_days == 9
    monkeypatch.setattr("sys.argv", ["prog"])
    options = main.args_to_options(main.parse_args())
    assert options.enrich_pdp is False and options.pdp_refresh_days is None


def test_refresh_discovery_flag_reaches_options() -> None:
    with patch.object(sys, "argv", ["get_store_url_and_tags"]):
        assert args_to_options(parse_args()).refresh_discovery is False
    with patch.object(sys, "argv", ["get_store_url_and_tags", "--refresh-discovery"]):
        assert args_to_options(parse_args()).refresh_discovery is True


def test_fresh_session_flag_reaches_options() -> None:
    with patch.object(sys, "argv", ["main.py"]):
        assert args_to_options(parse_args()).fresh_session is False
    with patch.object(sys, "argv", ["main.py", "--fresh-session"]):
        assert args_to_options(parse_args()).fresh_session is True
