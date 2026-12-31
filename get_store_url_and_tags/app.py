"""High-level pipeline: discovery -> optional scraping -> optional storage. Used by main."""

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .config import Config
from .discovery.cache import CACHE_FILE_NAME, DiscoveryCache
from .models import Product, StoreLink
from .orchestrator import DiscoveryOrchestrator
from .output import dump_discovered_urls, emit_discovery_summary
from .summary import ScrapeStats, StoreSummary, build_summaries, exit_code_for
from .tagging.normalizer import TagNormalizer
from .utils.browser import SESSION_DIR_NAME, BrowserPool
from .utils.logger import get_logger

logger = get_logger(__name__)

_tag_normalizer = TagNormalizer()


def _category_path_segments(category: str) -> list[str]:
    """Split CLI category path into segments; normalize each via TagNormalizer when possible."""
    raw = [p.strip() for p in category.split("/") if p.strip()]
    out: list[str] = []
    for part in raw:
        canonical = _tag_normalizer.normalize_tag(part)
        out.append(canonical if canonical is not None else part)
    return out


def _tags_match_category_filter(entry_tags: list[str], needle: list[str]) -> bool:
    """
    True if needle appears as a contiguous subsequence of entry_tags (segment equality, case-insensitive).
    So ``Bottoms`` matches ``Womens/Bottoms/Jeans``, and ``Womens/Bottoms`` matches that path and ``Womens/Bottoms``.
    """
    if not needle:
        return True
    n = len(needle)
    if n > len(entry_tags):
        return False
    for i in range(len(entry_tags) - n + 1):
        if all(entry_tags[i + j].casefold() == needle[j].casefold() for j in range(n)):
            return True
    return False


@dataclass
class PipelineOptions:
    """
    Options for run_pipeline (filled from CLI or callers).
    See README.md for full config docs; main.py parse_args() maps CLI here.
    """

    stores_filter: list[str] | None = None  # None = all stores
    headless: bool = True
    dump_urls: bool = False  # --dump-store-urls: write discovered URLs to debug/
    disable_fetch_clothing_items: bool = False  # discovery only, no scraping
    sequential: bool = False  # --sequential: run discovery and scraping one store at a time
    category: str | None = (
        None  # e.g. "Bottoms" or "Womens/Bottoms/Jeans"; filter discovery entries
    )
    output_json: bool = False
    dump_item_html: bool = False  # save listing page HTML to debug/ for parser development
    max_urls_per_shop: int | None = None  # cap URLs per store (verification/debug)
    store_in_database: bool = False
    delete_stale_items_days: int | None = None  # if set, delete products older than this many days
    summary_json: Path | None = (
        None  # --summary-json: write the per-store summary here (main.py writes it)
    )
    gallery: bool = False  # --gallery: save every image-server view of each product
    enrich_pdp: bool = (
        False  # --enrich-pdp: read each due product page (JSON-LD) after the listings
    )
    fresh_session: bool = False  # --fresh-session: do not load saved cookies (they are saved again)
    refresh_discovery: bool = False  # --refresh-discovery: ignore the saved URL lists
    ignore_block_rest: bool = (
        False  # --ignore-block-rest: run stores that are resting after a block
    )
    pdp_refresh_days: float | None = None  # --pdp-refresh-days: None = the config setting
    debug_dir: Path | None = None  # where to write dump_store_urls / dump_item_html
    html_sink: Callable[[str, str], None] | None = None  # gets (url, html) of each page scraped
    progress: Callable[[str], None] | None = None  # gets a short line as each phase starts


@dataclass
class PipelineResult:
    """Result of run_pipeline."""

    entries: list[StoreLink] = field(default_factory=list)
    products: list[Product] | None = None
    summaries: list[StoreSummary] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        """0 when every store with a parser returned products, 2 otherwise."""
        return exit_code_for(self.summaries)


async def run_pipeline(
    config: Config,
    options: PipelineOptions,
) -> PipelineResult:
    """
    Run the pipeline with one browser pool, started on first use and closed at the end.
    See _run_pipeline for the steps.
    """
    pool = BrowserPool(
        headless=options.headless,
        user_agent=config.settings.user_agent,
        channel=config.settings.browser_channel,
    )
    try:
        return await _run_pipeline(config, options, pool)
    finally:
        await pool.close()


async def _run_pipeline(
    config: Config,
    options: PipelineOptions,
    pool: BrowserPool,
) -> PipelineResult:
    """
    Run discovery, optional category filter, optional dump, optional scraping, optional storage.
    Returns PipelineResult(entries, products). Does not emit to stdout; caller calls output.emit_*.
    """
    if options.delete_stale_items_days is not None and not options.store_in_database:
        raise ValueError(
            "--delete-stale-items requires --store-in-database "
            "(cleanup only makes sense for rows this run refreshes)."
        )

    if options.debug_dir is None:
        options.debug_dir = Path(__file__).resolve().parent / "debug"  # noqa: ASYNC240 (path math only, no I/O)

    logger.info("Discovery phase starting ...")
    pool.session_dir = options.debug_dir / SESSION_DIR_NAME
    pool.fresh_session = options.fresh_session
    guard = _build_guard(config, options, options.debug_dir)
    orchestrator = DiscoveryOrchestrator(
        config=config,
        headless=options.headless,
        pool=pool,
        guard=guard,
        cache=DiscoveryCache(
            options.debug_dir / CACHE_FILE_NAME,
            config.settings.discovery_cache_days,
            refresh=options.refresh_discovery,
        ),
    )
    try:
        if options.progress:
            options.progress("Starting discovery")
        entries = await orchestrator.run(
            stores=options.stores_filter, sequential=options.sequential
        )
    finally:
        await orchestrator.close()
    found_before_filter = {e.name for e in entries}
    logger.info("Discovery phase complete: %d entries", len(entries))

    if options.category:
        category_tags = _category_path_segments(options.category)
        entries = [e for e in entries if _tags_match_category_filter(e.tags, category_tags)]
        if not entries:
            raise ValueError(
                f"Category '{options.category}' not found or filtered out after discovery."
            )
        logger.info(
            "Filtered down to %d matching entries for category '%s'.",
            len(entries),
            options.category,
        )

    emit_discovery_summary(entries)

    if options.dump_urls and entries:
        dump_discovered_urls(entries, options.debug_dir)

    products: list[Product] | None = None
    scrape_stats: dict[str, ScrapeStats] | None = None
    if entries and not options.disable_fetch_clothing_items:
        from .scraping.orchestrator import ScrapingOrchestrator
        from .scraping.structured import PARSER_STRUCTURED

        logger.info(
            "Scraping phase starting (%s) ...",
            "sequential (one store at a time)" if options.sequential else "parallel per store",
        )
        if options.progress:
            options.progress("Starting scrape")
        save_products = _product_saver() if options.store_in_database else None
        scraping_orchestrator = ScrapingOrchestrator(
            headless=options.headless,
            dump_item_html=options.dump_item_html,
            debug_dir=options.debug_dir,
            html_sink=options.html_sink,
            settings=config.settings,
            pool=pool,
            structured_stores=[st.name for st in config.stores if st.parser == PARSER_STRUCTURED],
            max_pages={st.name: st.max_pages for st in config.stores},
            default_genders={
                st.name: st.default_gender for st in config.stores if st.default_gender
            },
            proxies={st.name: st.proxy_env for st in config.stores if st.proxy_env},
            headed_stores={st.name for st in config.stores if st.headless is False},
            session_stores={st.name for st in config.stores if st.keep_session},
            guard=guard,
            enrich_pdp=options.enrich_pdp,
            galleries=_galleries(config.stores) if options.gallery else None,
            pdp_select=_pdp_selector(options, config.settings) if options.enrich_pdp else None,
            save_products=save_products,
            store_domains={st.name: (st.domain, *st.extra_domains) for st in config.stores},
            robots_read_by_hand=config.robots_read_by_hand,
        )
        products = await scraping_orchestrator.run(
            entries,
            max_urls_per_shop=options.max_urls_per_shop,
            sequential=options.sequential,
        )
        stats = scraping_orchestrator.store_stats
        scrape_stats = stats if isinstance(stats, dict) else {}

    if options.delete_stale_items_days is not None:
        if options.disable_fetch_clothing_items:
            logger.info(
                "Stale product delete skipped: --disable-fetch-clothing-items is set, "
                "so no store was refreshed in this run."
            )
        else:
            _delete_stale_for_refreshed_stores(
                options.delete_stale_items_days,
                products or [],
                options.stores_filter,
                entries,
                scrape_stats=scrape_stats,
                stopped_reasons={
                    n: c.stopped_reason for n, c in guard.counts.items() if c.stopped_reason
                },
            )

    if options.store_in_database and not options.disable_fetch_clothing_items:
        _log_hidden_products(options.stores_filter)

    from .scraping.scrapers import get_registered_store_names
    from .scraping.structured import PARSER_STRUCTURED

    in_scope = [
        st for st in config.stores if not options.stores_filter or st.name in options.stores_filter
    ]
    if options.category:
        # Only stores that have the category were asked about; a store whose
        # discovery found nothing at all is still reported.
        in_scope = [
            st
            for st in in_scope
            if st.name not in found_before_filter or any(e.name == st.name for e in entries)
        ]
    refused = getattr(orchestrator, "refused_stores", {})
    refused = refused if isinstance(refused, dict) else {}
    guard.save_state()  # also when scraping did not run: discovery pages count in the budget
    strategies = getattr(orchestrator, "strategies_used", {})
    summaries = build_summaries(
        store_names=[st.name for st in in_scope],
        strategies=strategies if isinstance(strategies, dict) else {},
        entries=entries,
        scrape_stats=scrape_stats,
        parser_stores=[
            *get_registered_store_names(),
            *(st.name for st in config.stores if st.parser == PARSER_STRUCTURED),
            # a store with no parser that still gave products through the JSON-LD fallback
            *(name for name, st in (scrape_stats or {}).items() if st.products),
        ],
        disabled_stores=[st.name for st in in_scope if st.disabled_reason],
        scraped=not options.disable_fetch_clothing_items,
        discovery_pages={n: c.discovery_fetched for n, c in guard.counts.items()},
        stopped_reasons={n: c.stopped_reason for n, c in guard.counts.items() if c.stopped_reason}
        | refused,
        cached_stores=getattr(orchestrator, "cached_stores", set()),
        blocked_stores=[*(n for n, c in guard.counts.items() if c.blocked), *refused],
        storing=options.store_in_database,
    )
    return PipelineResult(entries=entries, products=products, summaries=summaries)


def _build_guard(config: Config, options: PipelineOptions, debug_dir: Path):
    """The one crawl guard of the run: discovery and scraping share its pacing, budget and blocks."""
    from .scraping.orchestrator import ScrapingOrchestrator

    return ScrapingOrchestrator._build_guard(
        config.settings,
        {st.name: st.daily_page_budget for st in config.stores if st.daily_page_budget},
        debug_dir / "crawl_state.json",
        {
            st.name: (
                st.crawl_delay_min_seconds
                if st.crawl_delay_min_seconds is not None
                else config.settings.crawl_delay_min_seconds,
                st.crawl_delay_max_seconds
                if st.crawl_delay_max_seconds is not None
                else config.settings.crawl_delay_max_seconds,
            )
            for st in config.stores
            if st.crawl_delay_min_seconds is not None or st.crawl_delay_max_seconds is not None
        },
        {st.name: st.block_backoff_seconds for st in config.stores if st.block_backoff_seconds},
        options.ignore_block_rest,
    )


def pdp_due(fetched_at: str | None, refresh_days: float, now: datetime | None = None) -> bool:
    """True when a product page was never read (None), cannot be dated, or was read more than
    refresh_days ago."""
    if not fetched_at:
        return True
    try:
        when = datetime.fromisoformat(fetched_at.replace("Z", "+00:00"))
    except ValueError:
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return (now or datetime.now(UTC)) - when > timedelta(days=refresh_days)


def _galleries(stores) -> dict:
    """Gallery configs of the stores that set one (a store with a bad block is skipped, logged)."""
    from .scraping.scene7 import GalleryConfig

    result = {}
    for store in stores:
        if not store.gallery:
            continue
        try:
            result[store.name] = GalleryConfig.from_dict(store.gallery)
        except (ValueError, TypeError) as e:
            logger.error("[%s] Gallery config ignored: %s", store.name, e)
    return result


def _product_saver() -> Callable[[list[Product]], list[Product]]:
    """The save function for the scraping stage. It connects now, so that missing credentials
    stop the run before hours of scraping."""
    provider = _get_storage_provider()
    provider.connect()

    def save(products: list[Product]) -> list[Product]:
        failed: list[Product] = []
        provider.upsert_many(products, failed)
        return failed

    return save


def _pdp_selector(options: PipelineOptions, settings) -> Callable[[list[Product]], list[Product]]:
    """Pick the products whose page is due: new, never read (or failed), or older than N days.

    With --store-in-database the read times come from storage. Without it nothing is stored,
    so every product is due and only the crawl guard's recent-page memory skips pages."""
    refresh_days = (
        options.pdp_refresh_days
        if options.pdp_refresh_days is not None
        else getattr(settings, "pdp_refresh_days", 30.0)
    )

    def select(products: list[Product]) -> list[Product]:
        stamps: dict[str, str | None] = {}
        if options.store_in_database:
            links = [p.item_link for p in products if p.item_link]
            try:
                stamps = _get_storage_provider().get_pdp_fetched_at(links)
            except Exception as e:
                logger.error("Could not look up product page times, reading every page: %s", e)
        now = datetime.now(UTC)
        return [p for p in products if pdp_due(stamps.get(p.item_link or ""), refresh_days, now)]

    return select


def _delete_stale_for_refreshed_stores(
    days: int,
    products: list[Product],
    stores_filter: list[str] | None,
    entries: list[StoreLink],
    scrape_stats: dict[str, ScrapeStats] | None = None,
    stopped_reasons: dict[str, str] | None = None,
) -> None:
    """Delete stale rows only for stores that produced products and finished all their URLs.

    A store with 0 products (failed or blocked scrape) keeps all its rows. So does a
    store the crawl guard stopped part way (block or budget), or one that scraped fewer
    URLs than discovery found: the categories it did not reach would look stale.
    """
    produced = {p.store for p in products}
    refreshed = set(produced)
    found: dict[str, int] = {}
    for e in entries:
        found[e.name] = found.get(e.name, 0) + 1
    for name in sorted(refreshed):
        stats = (scrape_stats or {}).get(name)
        reason = (stopped_reasons or {}).get(name) or (stats.stopped_reason if stats else None)
        if reason:
            logger.warning(
                "Stale product delete skipped for store %r: it was stopped part way (%s).",
                name,
                reason,
            )
            refreshed.discard(name)
        elif stats is not None and stats.urls_scraped < found.get(name, 0):
            logger.warning(
                "Stale product delete skipped for store %r: scraped %d of %d URLs.",
                name,
                stats.urls_scraped,
                found[name],
            )
            refreshed.discard(name)
    in_scope = set(stores_filter) if stores_filter else {e.name for e in entries} | refreshed
    # A store that gave products and was removed above already has its reason in the log.
    for name in sorted(in_scope - produced):
        stats = (scrape_stats or {}).get(name)
        reason = (stopped_reasons or {}).get(name) or (stats.stopped_reason if stats else None)
        if stats is not None and stats.error:
            why = f"its scrape failed ({stats.error})"
        elif reason:
            why = f"it produced 0 products in this run and was stopped ({reason})"
        else:
            why = "it produced 0 products in this run"
        logger.warning("Stale product delete skipped for store %r: %s.", name, why)
    store_scope = sorted(refreshed & in_scope)
    if not store_scope:
        logger.info("Stale product delete skipped: no store was fully refreshed in this run.")
        return

    cutoff = datetime.now(UTC) - timedelta(days=days)
    provider = _get_storage_provider()
    try:
        removed = provider.delete_items_not_updated_since(cutoff, store_names=store_scope)
    except NotImplementedError as e:
        logger.error("Stale product delete is not supported for this storage backend (%s)", e)
    except Exception as e:
        logger.exception("Stale product delete failed: %s", e)
    else:
        logger.info(
            "Stale product delete: removed %d row(s) (stores %r; updated_at before %s)",
            removed,
            store_scope,
            cutoff.isoformat(),
        )


def _log_hidden_products(stores_filter: list[str] | None) -> None:
    """Log, per store, how many products the catalog hides because they were not seen for a long time.

    A store that stays blocked keeps its old rows; this line shows how many of them users no longer see.
    A failure here is logged and never stops the run."""
    try:
        counts = _get_storage_provider().hidden_product_counts()
    except Exception as e:
        logger.warning("Could not read the hidden product counts: %s", e)
        return
    if not isinstance(counts, dict):
        return
    shown = {
        name: n for name, n in counts.items() if n and (not stores_filter or name in stores_filter)
    }
    if not shown:
        logger.info("Hidden products (not seen for a long time): none.")
        return
    for name in sorted(shown):
        logger.info(
            "Hidden products for store %r: %d (not seen for a long time).", name, shown[name]
        )


def _get_storage_provider():
    """Return the storage provider. Supabase is the only backend.

    Raises ValueError for any other `STORAGE_BACKEND` value, so a run does not save to a
    database that the settings did not ask for.
    Used for `--store-in-database` upserts and for `--delete-stale-items`.
    """
    from .storage import SupabaseStorageProvider

    backend = os.environ.get("STORAGE_BACKEND", "").strip().lower()
    if backend not in ("", "supabase"):
        raise ValueError(
            f"STORAGE_BACKEND={backend!r} is not supported. Use 'supabase' or leave it unset."
        )
    # SupabaseStorageProvider checks SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY when first
    # used (e.g. `upsert()`).
    return SupabaseStorageProvider(
        url=os.environ.get("SUPABASE_URL"),
        key=os.environ.get("SUPABASE_SERVICE_ROLE_KEY"),
    )
