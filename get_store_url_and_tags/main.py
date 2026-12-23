#!/usr/bin/env python3
"""
Store Category URL Discovery and Tagging System

Discovers category URLs from clothing store websites and auto-generates
tags for use by the clothing item scraper. Optionally scrapes product
listings from those URLs using per-store parsers (scrapers).

Usage (after `uv sync`, from the repo root):
    mall-e-scrape                  # same as: python -m get_store_url_and_tags
    mall-e-scrape --stores Abercrombie
    mall-e-scrape --disable-fetch-clothing-items  # discovery only
    mall-e-scrape --headless=false
    mall-e-scrape --dump-store-urls --max-urls-per-shop 2  # verify stores
    mall-e-scrape check-store Abercrombie [--save-fixture]  # one store, one page, a short report

See README.md for full docs: config options, adding stores, scrapers (parsers), and debug options.
"""

import argparse
import asyncio
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

# Load .env into os.environ so STORAGE_BACKEND, SUPABASE_*, etc. work from a .env file
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from get_store_url_and_tags.app import PipelineOptions, run_pipeline
from get_store_url_and_tags.check_store import check_store, format_check
from get_store_url_and_tags.config import load_config
from get_store_url_and_tags.output import emit_products
from get_store_url_and_tags.summary import (
    EXIT_STORE_FAILED,
    format_summary,
    git_commit,
    write_summary_json,
)
from get_store_url_and_tags.utils.logger import get_logger, setup_logging

logger = get_logger(__name__)


def _positive_int(value: str) -> int:
    try:
        v = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid integer: {value!r}") from exc
    if v <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return v


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Discover and tag category URLs from clothing stores",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
    %(prog)s                           Process all configured stores
    %(prog)s --stores Abercrombie      Process only Abercrombie
    %(prog)s --stores "A,B"            Process stores A and B
    %(prog)s --dump-store-urls         Dump discovered store URLs to debug/
    %(prog)s --config ./my-stores.json Use custom config file
    %(prog)s --sequential               Run one store at a time (no parallel)
        """,
    )

    # --- Store selection and config ---
    parser.add_argument(
        "--stores",
        type=str,
        default=None,
        help="Comma-separated list of store names to process (default: all)",
    )
    parser.add_argument(
        "--config",
        type=str,
        default=None,
        help="Path to stores.json config file (default: config/stores.json)",
    )

    # --- Debug / verification (see README §5) ---
    parser.add_argument(
        "--dump-store-urls",
        action="store_true",
        help="Dump discovered category URLs to debug/<store>_urls_<timestamp>.json",
    )
    parser.add_argument(
        "--max-urls-per-shop",
        type=_positive_int,
        default=None,
        help="Cap category URLs scraped per store (for quick verification; e.g. 2)",
    )
    parser.add_argument(
        "--dump-item-html",
        action="store_true",
        help="Save product listing HTML to debug/<safe_url>-dump.html for writing new parsers",
    )

    # --- Browser and pipeline ---
    parser.add_argument(
        "--headless",
        type=str,
        default="true",
        choices=["true", "false"],
        help="Run browser headless (default: true); use false if site has bot checks",
    )
    parser.add_argument(
        "--disable-fetch-clothing-items",
        action="store_true",
        help="Run discovery only; do not scrape product listings",
    )
    parser.add_argument(
        "--sequential",
        action="store_true",
        help="Run discovery and scraping one store at a time (no parallel stores)",
    )
    parser.add_argument(
        "--category",
        type=str,
        default=None,
        help=(
            "After discovery, keep URLs whose tag path contains this segment sequence "
            "(e.g. Bottoms matches Womens/Bottoms/Jeans; New Arrivals matches …/New Arrivals/…)"
        ),
    )

    # --- Output ---
    parser.add_argument(
        "--summary-json",
        type=Path,
        default=None,
        metavar="PATH",
        help="Write the per-store run summary as JSON to PATH (the table always goes to stderr)",
    )
    parser.add_argument(
        "--json", action="store_true", help="Emit scraped products as JSON to stdout"
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true", help="Enable verbose (DEBUG) logging"
    )
    parser.add_argument(
        "--log-dir",
        metavar="DIR",
        default=None,
        help="Directory for log files (default: $MALL_E_LOG_DIR, else ./logs)",
    )
    parser.add_argument(
        "--store-in-database",
        action="store_true",
        help="Persist scraped products to storage backend (default: Supabase)",
    )
    parser.add_argument(
        "--enrich-pdp",
        action="store_true",
        help=(
            "After the listings, open the product page of each new product, or each product "
            "not read in the last --pdp-refresh-days days, and store its JSON-LD facts "
            "(description, brand, colour, material, prices, stock, images)."
        ),
    )
    parser.add_argument(
        "--gallery",
        action="store_true",
        help=(
            "After the listings (and product pages), ask the store's image server which views "
            "each product has (stores with a gallery block in stores.json) and save them all."
        ),
    )
    parser.add_argument(
        "--refresh-discovery",
        action="store_true",
        help=(
            "Run discovery for every store, even when a saved URL list is younger than "
            "discovery_cache_days. The new list replaces the saved one."
        ),
    )
    parser.add_argument(
        "--fresh-session",
        action="store_true",
        help=(
            "Do not load the saved cookies of stores with keep_session. The cookies from this "
            "run are saved and replace the old ones."
        ),
    )
    parser.add_argument(
        "--ignore-block-rest",
        action="store_true",
        help=(
            "Run stores that are resting after a block (see block_rest_hours in the README). "
            "For a manual test only."
        ),
    )
    parser.add_argument(
        "--pdp-refresh-days",
        type=_positive_int,
        metavar="DAYS",
        default=None,
        help="With --enrich-pdp: read a product page again after DAYS days (default: config, 30).",
    )
    parser.add_argument(
        "--delete-stale-items",
        type=_positive_int,
        metavar="DAYS",
        default=None,
        dest="delete_stale_items",
        help=(
            "After the run, delete catalog rows with updated_at older than DAYS days "
            "(Supabase: products table). Requires --store-in-database. Only stores that "
            "produced products in this run are cleaned; skipped when "
            "--disable-fetch-clothing-items is set."
        ),
    )

    return parser.parse_args()


def args_to_options(args: argparse.Namespace) -> PipelineOptions:
    """Build PipelineOptions from parsed CLI args."""
    stores_filter = None
    if args.stores:
        stores_filter = [s.strip() for s in args.stores.split(",")]

    return PipelineOptions(
        stores_filter=stores_filter,
        headless=args.headless.lower() == "true",
        dump_urls=args.dump_store_urls,
        disable_fetch_clothing_items=args.disable_fetch_clothing_items,
        sequential=args.sequential,
        category=args.category,
        output_json=args.json,
        dump_item_html=args.dump_item_html,
        max_urls_per_shop=args.max_urls_per_shop,
        store_in_database=args.store_in_database,
        delete_stale_items_days=args.delete_stale_items,
        enrich_pdp=args.enrich_pdp,
        gallery=args.gallery,
        pdp_refresh_days=args.pdp_refresh_days,
        refresh_discovery=args.refresh_discovery,
        fresh_session=args.fresh_session,
        ignore_block_rest=args.ignore_block_rest,
        summary_json=args.summary_json,
        debug_dir=Path(__file__).resolve().parent / "debug",
    )


def parse_check_store_args(argv: list[str]) -> argparse.Namespace:
    """Arguments of the check-store command: python -m get_store_url_and_tags check-store <Name>."""
    parser = argparse.ArgumentParser(
        prog="get_store_url_and_tags check-store",
        description=(
            "Run discovery for one store, scrape one category page and print whether the store "
            "works: strategy, URL count, sample URLs, product count, missing fields, samples."
        ),
    )
    parser.add_argument("store", help="Store name as in config/stores.json (case-insensitive)")
    parser.add_argument("--config", default=None, help="Path to stores.json")
    parser.add_argument(
        "--save-fixture",
        action="store_true",
        help="Save the scraped page (cleaned) to tests/fixtures/<store_slug>/<name>.html",
    )
    parser.add_argument("--dump-store-urls", action="store_true", help="Also dump discovered URLs")
    parser.add_argument("--dump-item-html", action="store_true", help="Also dump the raw page HTML")
    parser.add_argument("--headless", default="true", choices=["true", "false"])
    parser.add_argument("--verbose", "-v", action="store_true")
    parser.add_argument("--log-dir", default=None)
    return parser.parse_args(argv)


async def check_store_main(argv: list[str]) -> int:
    """Entry for check-store. Exit 0 when the store gave products, 2 when it did not, 1 on error."""
    args = parse_check_store_args(argv)
    setup_logging(level=logging.DEBUG if args.verbose else logging.ERROR, log_dir=args.log_dir)
    try:
        config = load_config(args.config)
        result = await check_store(
            config,
            args.store,
            save_fixture=args.save_fixture,
            headless=args.headless == "true",
            dump_item_html=args.dump_item_html,
            dump_urls=args.dump_store_urls,
        )
    except (FileNotFoundError, ValueError) as e:
        print(f"check-store: {e}", file=sys.stderr)
        return 1
    print(format_check(result))
    return 0 if result.ok else EXIT_STORE_FAILED


def parse_enrich_args(argv: list[str]) -> argparse.Namespace:
    """Arguments of the enrich command: python -m get_store_url_and_tags enrich."""
    parser = argparse.ArgumentParser(
        prog="get_store_url_and_tags enrich",
        description=(
            "Tag products with a local Ollama model: category, colour, pattern, material, fit, "
            "sleeve, neckline, occasion, season. Tags products with no LLM tags or whose name, "
            "description or image URLs changed. The stores take turns, one product each."
        ),
    )
    parser.add_argument("--stores", default=None, help="Comma-separated store names (default: all)")
    parser.add_argument(
        "--limit",
        type=_positive_int,
        default=None,
        help="Try to tag at most N products; products skipped as already tagged do not count",
    )
    parser.add_argument("--model", default=None, help="Ollama model (default: qwen3.5:9b)")
    parser.add_argument("--ollama-url", default=None, help="Ollama URL (default: localhost:11434)")
    parser.add_argument("--force", action="store_true", help="Tag again even when the hash matches")
    parser.add_argument(
        "--workers",
        type=_positive_int,
        default=1,
        help="Products tagged at the same time (default 1; set OLLAMA_NUM_PARALLEL to match)",
    )
    parser.add_argument(
        "--max-seconds",
        type=_positive_int,
        default=60,
        help=(
            "Most model time for one product, first attempt and retry together (default 60). "
            "With --workers it includes the wait for Ollama"
        ),
    )
    parser.add_argument(
        "--photo-cache-dir",
        default=None,
        help="Where downloaded photos are kept by URL (default: ~/.cache/mall-e-photos)",
    )
    parser.add_argument("--verbose", "-v", action="store_true")
    parser.add_argument("--log-dir", default=None)
    return parser.parse_args(argv)


async def enrich_main(argv: list[str]) -> int:
    """Entry for enrich. Exit 0 when nothing failed, 2 when some products failed, 1 on error."""
    from get_store_url_and_tags.app import _get_storage_provider
    from get_store_url_and_tags.enrichment.ollama_client import (
        DEFAULT_MODEL,
        DEFAULT_URL,
        OllamaClient,
    )
    from get_store_url_and_tags.enrichment.photos import PhotoFetcher
    from get_store_url_and_tags.enrichment.runner import enrich
    from get_store_url_and_tags.utils.crawl_guard import CrawlGuard

    args = parse_enrich_args(argv)
    setup_logging(level=logging.DEBUG if args.verbose else logging.INFO, log_dir=args.log_dir)
    client = OllamaClient(
        model=args.model or DEFAULT_MODEL, base_url=args.ollama_url or DEFAULT_URL
    )
    if not client.is_up():
        print(
            f"enrich: Ollama is not answering at {client.base_url} for {client.model}",
            file=sys.stderr,
        )
        return 1
    stores = [s.strip() for s in args.stores.split(",")] if args.stores else None
    settings = load_config(None).settings
    guard = CrawlGuard(
        image_delay_min=settings.image_delay_min_seconds,
        image_delay_max=settings.image_delay_max_seconds,
    )
    loop = asyncio.get_running_loop()

    def wait_for_image(host: str) -> None:
        # Worker threads wait on the guard's pacing, which runs on this loop.
        asyncio.run_coroutine_threadsafe(guard.before_image(host), loop).result()

    cache_dir = (
        Path(args.photo_cache_dir)
        if args.photo_cache_dir
        else Path.home() / ".cache" / "mall-e-photos"
    )
    photos = PhotoFetcher(cache_dir, settings.http_agent, wait_for_image)
    try:
        result = await asyncio.to_thread(
            enrich,
            _get_storage_provider(),
            client,
            stores,
            args.limit,
            args.force,
            photos,
            workers=args.workers,
            max_seconds=args.max_seconds,
        )
    except (ValueError, NotImplementedError) as e:
        print(f"enrich: {e}", file=sys.stderr)
        return 1
    print(f"enrich: tagged {result.tagged}, skipped {result.skipped}, failed {result.failed}")
    for line in result.store_summaries():
        print(line)
    print(result.summary())
    for line in result.dropped_summaries():
        print(line)
    print(
        f"enrich photos: {photos.downloads} downloaded, {photos.cache_hits} from cache, "
        f"{photos.refused} refused, hosts stopped: {', '.join(sorted(photos.stopped_hosts())) or 'none'}"
    )
    return 2 if result.failed else 0


async def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "check-store":
        return await check_store_main(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "enrich":
        return await enrich_main(sys.argv[2:])
    args = parse_args()
    # Read now: the checkout can change during a long run, and the environment may fill in
    # args below, which must not reach the summary.
    run_info = {
        "commit": git_commit(),
        "started_at": datetime.now(UTC).isoformat(),
        "options": {k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()},
    }

    log_level = logging.DEBUG if args.verbose else logging.INFO
    setup_logging(level=log_level, log_dir=args.log_dir)

    logger.info("=" * 60)
    logger.info("Store Category URL Discovery System")
    logger.info("=" * 60)

    try:
        config = load_config(args.config)
        logger.info("Loaded %d stores from config", len(config.stores))
    except FileNotFoundError as e:
        logger.error("Config file not found: %s", e)
        return 1
    except Exception as e:
        logger.error("Failed to load config: %s", e)
        return 1

    if args.stores:
        logger.info("Filtering to stores: %s", [s.strip() for s in args.stores.split(",")])

    if args.delete_stale_items is None:
        raw = os.environ.get("DELETE_STALE_ITEMS_DAYS", "").strip()
        if raw:
            try:
                v = int(raw)
                if v <= 0:
                    raise ValueError()
                args.delete_stale_items = v
            except ValueError:
                logger.error(
                    "DELETE_STALE_ITEMS_DAYS must be a positive integer, got %r",
                    raw,
                )
                return 1

    if args.delete_stale_items is not None and not args.store_in_database:
        logger.error(
            "--delete-stale-items (or DELETE_STALE_ITEMS_DAYS) requires --store-in-database."
        )
        return 1

    options = args_to_options(args)

    try:
        result = await run_pipeline(config, options)
    except ValueError as e:
        logger.error("%s", e)
        return 1
    except Exception as e:
        logger.exception("Pipeline failed: %s", e)
        return 1

    if result.products is not None:
        if not result.products:
            logger.info("No products found.")
        else:
            emit_products(
                result.products,
                format="json" if options.output_json else "text",
            )

    logger.info("=" * 60)

    if result.summaries:
        print(format_summary(result.summaries), file=sys.stderr)
    if options.summary_json is not None:
        try:
            run_info["ended_at"] = datetime.now(UTC).isoformat()
            write_summary_json(result.summaries, options.summary_json, run=run_info)
        except OSError as e:
            logger.error("Could not write summary to %s: %s", options.summary_json, e)
            return 1
    return result.exit_code


def run() -> None:
    """Entry point for the CLI."""
    try:
        code = asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Interrupted by user")
        code = 130
    sys.exit(code)


if __name__ == "__main__":
    run()
