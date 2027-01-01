import asyncio
import random
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Optional
from urllib.parse import urldefrag, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from ..filters.robots_checker import RobotsChecker
from ..models import Product, StoreLink
from ..summary import ScrapeStats
from ..tagging.gender import apply_gender
from ..tagging.size_ranges import add_name_types, apply_size_ranges
from ..utils.browser import BrowserPool, DisplayError
from ..utils.crawl_guard import DEFAULT_SUSPECT_BLOCK_BYTES, CrawlGuard
from ..utils.logger import get_logger
from ..utils.product_key import product_key
from .base import BaseScraper
from .link_check import LinkCheck
from .pdp import PdpEnricher
from .scene7 import GalleryConfig, Scene7Gallery
from .scrapers import get_scraper_for_store
from .shopify_sizes import add_feed_sizes, read_size_feed
from .structured import StructuredScraper

if TYPE_CHECKING:
    from ..config import Settings

logger = get_logger(__name__)

# Above this many links for each link without its query part, the run warns: the store
# probably gives the same product under several links.
MAX_LINKS_PER_PAGE_LINK = 3

# Max concurrent store tasks (browser contexts) to limit memory/CPU
MAX_CONCURRENT_STORES = 3  # used when no settings are given


def _link_key(link: str | None) -> str | None:
    """Key for matching the same product across pages: no fragment, no trailing slash."""
    if not link:
        return None
    return urldefrag(link.strip())[0].rstrip("/")


def _without_query(link: str) -> str:
    return urlunsplit(urlsplit(link)._replace(query="")).rstrip("/")


def _count_links(store_name: str, products: list[Product], stats: ScrapeStats) -> None:
    links = {key for p in products if (key := _link_key(p.item_link))}
    stats.distinct_links = len(links)
    stats.distinct_links_no_query = len({_without_query(link) for link in links})
    if stats.distinct_links > MAX_LINKS_PER_PAGE_LINK * stats.distinct_links_no_query:
        logger.warning(
            "[%s] %d distinct links but only %d without the query part: the same products may "
            "be stored more than once",
            store_name,
            stats.distinct_links,
            stats.distinct_links_no_query,
        )


def _extend_unique(target: list, extra: list) -> None:
    for item in extra:
        if item not in target:
            target.append(item)


def merge_duplicate_products(products: list[Product]) -> tuple[list[Product], int]:
    """
    Merge products that share a link, or a store's product key, into one, keeping first-seen
    order and the first link, and the union of tags, image links and descriptions.
    Returns (merged, duplicates_merged). Products without a link are kept as they are.
    """
    merged: list[Product] = []
    by_key: dict[str, Product] = {}
    duplicates = 0
    for product in products:
        key = product_key(product.store, product.item_link) or _link_key(product.item_link)
        if key is None:
            merged.append(product)
            continue
        first = by_key.get(key)
        if first is None:
            first = replace(
                product,
                tags=list(product.tags),
                item_image_links=list(product.item_image_links),
                item_descriptions=list(product.item_descriptions),
                categories=[dict(c) for c in product.categories],
                sizes=list(product.sizes),
            )
            by_key[key] = first
            merged.append(first)
            continue
        duplicates += 1
        _extend_unique(first.tags, product.tags)
        _extend_unique(first.item_image_links, product.item_image_links)
        _extend_unique(first.item_descriptions, product.item_descriptions)
        _extend_unique(first.categories, product.categories)
        _extend_unique(first.sizes, product.sizes)
    return merged, duplicates


def _log_unknown_sizes(store_name: str, products: list[Product]) -> None:
    """One line per run with each label the normalizer does not know, and its product count."""
    unknown = Counter(s["label"] for p in products for s in p.sizes if s.get("system") is None)
    if unknown:
        logger.warning(
            "[%s] %d size labels are not known: %s",
            store_name,
            len(unknown),
            ", ".join(f"{label!r} ({count})" for label, count in unknown.most_common()),
        )


def _prepare(
    products: list[Product], scraper, check: LinkCheck, default_gender: str | None = None
) -> tuple[list[Product], int]:
    """Merge the duplicates, drop refused links and give each product its style group and
    gender, as it is stored."""
    merged, duplicates = merge_duplicate_products(products)
    merged = check.apply(merged)
    for product in merged:
        product.style_group_id = scraper.style_group_id(product)
        # After the merge: a gender on any one of its pages rules out the default.
        apply_gender(product, default_gender)
    apply_size_ranges(merged)  # after the gender: the size limits depend on it
    return merged, duplicates


class _StoreSaver:
    """Saves one store's products, sending only those that are new or changed since the last save.

    A category page counts as fetched only once its products are saved, so a run that is stopped
    does not make the next run skip pages whose products never reached storage."""

    def __init__(
        self,
        store_name: str,
        save: Callable[[list[Product]], list[Product]],
        lock: asyncio.Lock,
        guard: CrawlGuard,
    ):
        self.store_name = store_name
        self._save = save  # blocking; returns the products it could not save
        self._lock = lock  # one for all stores: they share the storage client
        self._guard = guard
        self._saved: dict[str, Product] = {}  # link key -> the product as last saved
        self._urls: list[tuple[str, float]] = []  # (page, when read) with products not saved yet
        self.unsaved: list[Product] = []  # what the last save could not store
        self._unlinked_failed = 0

    def counts(self) -> tuple[int, int]:
        """(saved, failed) products. A link whose latest save failed counts as failed only."""
        unsaved = {_link_key(p.item_link) for p in self.unsaved}
        return len(self._saved.keys() - unsaved), len(unsaved) + self._unlinked_failed

    def category_scraped(self, url: str) -> None:
        self._urls.append((url, time.time()))

    async def save(self, products: list[Product], last: bool = False) -> None:
        """Save the merged products so far. Products without a link cannot be stored; they are
        sent with the last save only, so that the provider reports them once."""
        batch = []
        for product in products:
            key = _link_key(product.item_link)
            if (key is None and last) or (key is not None and self._saved.get(key) != product):
                batch.append(deepcopy(product))
        await self._send(batch)

    async def retry(self) -> None:
        if self.unsaved:
            await self._send(self.unsaved)

    async def _send(self, batch: list[Product]) -> None:
        failed: list[Product] = []
        if batch:
            try:
                async with self._lock:
                    failed = await asyncio.to_thread(self._save, batch)
            except Exception as e:  # any storage error: keep scraping, try again at the next save
                logger.error("[%s] Saving %d products failed: %s", self.store_name, len(batch), e)
                failed = batch
            else:
                if failed:
                    logger.error(
                        "[%s] %d of %d products could not be saved",
                        self.store_name,
                        len(failed),
                        len(batch),
                    )
        failed_keys = {_link_key(p.item_link) for p in failed}
        # Products without a link are sent once, with the last save.
        self._unlinked_failed += sum(1 for p in failed if _link_key(p.item_link) is None)
        for product in batch:
            key = _link_key(product.item_link)
            if key is not None and key not in failed_keys:
                self._saved[key] = product
        self.unsaved = [p for p in failed if p.item_link]  # no link: a retry cannot help
        if failed_keys <= {None}:
            for url, read_at in self._urls:
                self._guard.mark_category_fetched(url, read_at)
            self._urls.clear()


class ScrapingOrchestrator:
    """
    Orchestrates product scraping from a list of store configuration entries.
    Runs one task per store in parallel (each store uses one browser context, sequential within store).
    """

    def __init__(
        self,
        headless: bool = False,
        headed_stores: set[str] | None = None,
        session_stores: set[str] | None = None,
        dump_item_html: bool = False,
        settings: Optional["Settings"] = None,
        max_concurrent_stores: int | None = None,
        pool: BrowserPool | None = None,
        structured_stores: Iterable[str] = (),
        debug_dir: Path | None = None,
        html_sink: Callable[[str, str], None] | None = None,
        max_pages: dict[str, int] | None = None,
        budgets: dict[str, int] | None = None,
        delays: dict[str, tuple[float, float]] | None = None,
        backoffs: dict[str, tuple[float, ...]] | None = None,
        crawl_state_path: Path | None = None,
        guard: CrawlGuard | None = None,
        ignore_block_rest: bool = False,
        enrich_pdp: bool = False,
        pdp_select: Callable[[list[Product]], list[Product]] | None = None,
        galleries: dict[str, GalleryConfig] | None = None,
        robots_checker: RobotsChecker | None = None,
        proxies: dict[str, str] | None = None,
        save_products: Callable[[list[Product]], list[Product]] | None = None,
        store_domains: dict[str, tuple[str, ...]] | None = None,
        robots_read_by_hand: Iterable[str] = (),
        default_genders: dict[str, str] | None = None,
    ):
        self.default_genders = default_genders or {}  # store name -> config "default_gender"
        # Store name -> its domains; a product link on another host is not saved.
        self.store_domains = store_domains
        # Blocking function that stores products and returns those it could not; None saves nothing.
        self.save_products = save_products
        self._save_lock = asyncio.Lock()
        self._savers: list[_StoreSaver] = []
        self.robots_checker = robots_checker or RobotsChecker(
            agent=getattr(settings, "robots_agent", "ClothingAggregatorBot"),
            request_agent=getattr(settings, "http_agent", None),
            read_by_hand=robots_read_by_hand,
        )
        self.proxies = proxies or {}  # store name -> env var NAME holding its proxy URL
        self.headless = headless
        self.session_stores = set(
            session_stores or ()
        )  # stores that keep cookies between pages and runs
        self.headed_stores = set(headed_stores or ())  # stores that always get a headed browser
        self.dump_item_html = dump_item_html
        self.settings = settings
        self.structured_stores = set(structured_stores)  # stores set to "parser": "structured"
        self.debug_dir = debug_dir  # where --dump-item-html writes (same folder as the URL dumps)
        self.html_sink = html_sink  # called with (url, html) for every page scraped
        self.max_pages = max_pages or {}  # store name -> pages per category (default 1)
        self.max_concurrent_stores = (
            max_concurrent_stores
            if max_concurrent_stores is not None
            else getattr(settings, "max_concurrent_stores", MAX_CONCURRENT_STORES)
        )
        self.start_jitter_seconds = getattr(settings, "store_start_jitter_seconds", 0.0)
        self._sleep = asyncio.sleep  # replaced in tests
        self.enrich_pdp = enrich_pdp  # --enrich-pdp: read each product page after the listings
        self.pdp_select = pdp_select  # picks the products whose page is due; None = all
        self.galleries = galleries or {}  # --gallery: store name -> image-server gallery config
        self.guard = guard or self._build_guard(
            settings, budgets, crawl_state_path, delays, backoffs, ignore_block_rest
        )
        self._owns_pool = pool is None
        self.pool = pool or BrowserPool(headless=headless)
        self.store_stats: dict[str, ScrapeStats] = {}  # filled by run(), read by the run summary

    @staticmethod
    def _build_guard(
        settings, budgets, state_path, delays=None, backoffs=None, ignore_block_rest=False
    ) -> CrawlGuard:
        def get(name, default):
            return getattr(settings, name, default) if settings else default

        return CrawlGuard(
            delay_min=get("crawl_delay_min_seconds", 2.0),
            delay_max=get("crawl_delay_max_seconds", 5.0),
            default_budget=get("daily_page_budget", 500),
            budgets=budgets,
            recent_days=get("recent_page_days", 7.0),
            image_delay_min=get("image_delay_min_seconds", 0.5),
            image_delay_max=get("image_delay_max_seconds", 1.5),
            backoff_seconds=tuple(get("block_backoff_seconds", (30.0, 120.0))),
            max_blocks_per_run=get("max_blocks_per_run", 3),
            block_delay_factor=get("block_delay_factor", 4.0),
            max_block_delay_seconds=get("max_block_delay_seconds", 300.0),
            block_rest_hours=get("block_rest_hours", 24.0),
            max_block_rest_days=get("max_block_rest_days", 7.0),
            ignore_block_rest=ignore_block_rest,
            state_path=state_path,
            delays=delays,
            backoffs=backoffs,
        )

    async def _scrape_one_store(
        self,
        store_name: str,
        store_entries: list[StoreLink],
        semaphore: asyncio.Semaphore,
        wait_first: bool = False,
    ) -> list[Product]:
        """Scrape all entries for a single store (one context, sequential requests)."""
        if wait_first and self.start_jitter_seconds > 0:
            wait = random.uniform(0.0, self.start_jitter_seconds)
            logger.info("[%s] Waiting %.0f s before scraping starts", store_name, wait)
            await self._sleep(wait)
        async with semaphore:
            rest = self.guard.apply_rest(store_name)
            if rest:  # before any page is opened
                stats = self.store_stats.setdefault(store_name, ScrapeStats())
                stats.stopped_reason = rest
                return []
            await self._apply_robots_delay(store_name, store_entries)
            proxy_env = self.proxies.get(store_name)
            if proxy_env:
                logger.info("[%s] Using a proxy for this store", store_name)
            page_args: dict = {}
            if store_name in self.session_stores:
                page_args.update(store=store_name, keep_session=True)
            if proxy_env:
                page_args["proxy_env"] = proxy_env
            if store_name in self.headed_stores:
                page_args["headless"] = False
            try:
                async with self.pool.page(**page_args) as page:
                    return await self._scrape_store_page(page, store_name, store_entries)
            except DisplayError as exc:
                logger.error("[%s] Skipped: %s", store_name, exc)
                stats = self.store_stats.setdefault(store_name, ScrapeStats())
                stats.stopped_reason = f"no display for headed browser: {exc}"
                return []

    async def _apply_robots_delay(self, store_name: str, store_entries: list[StoreLink]) -> None:
        """Read the store's robots.txt Crawl-delay and make it the guard's minimum delay."""
        if not store_entries:
            return
        try:
            seconds = await self.robots_checker.crawl_delay(store_entries[0].url)
        except Exception as e:  # robots.txt is optional input here: never stop the scrape for it
            logger.warning("[%s] Could not read the robots.txt Crawl-delay: %s", store_name, e)
            return
        self.guard.set_robots_delay(store_name, seconds)

    async def _scrape_store_page(
        self, page, store_name: str, store_entries: list[StoreLink]
    ) -> list[Product]:
        """Scrape all entries for one store on one page."""
        products: list[Product] = []
        stats = self.store_stats.setdefault(store_name, ScrapeStats())
        scraper: BaseScraper | None = None
        is_fallback = False
        probe_reason: str | None = None
        check = LinkCheck(
            store_name,
            None if self.store_domains is None else self.store_domains.get(store_name, ()),
        )
        saver = None
        if self.save_products is not None:
            saver = _StoreSaver(store_name, self.save_products, self._save_lock, self.guard)
            self._savers.append(saver)
        empty_in_a_row = 0
        stopped_skips = 0
        feed_sizes: dict[str, list[dict]] | None = None  # read once, when products first need it
        try:
            if store_name in self.structured_stores:
                scraper = StructuredScraper(store_name)
            else:
                scraper = get_scraper_for_store(store_name)
                if not scraper:
                    # No registered parser: try the structured data on the page.
                    scraper = StructuredScraper(store_name)
                    is_fallback = True
            page_wait = (
                getattr(self.settings, "scrape_page_wait_seconds", 2.5) if self.settings else 2.5
            )
            scroll_delay = (
                getattr(self.settings, "scrape_scroll_delay_seconds", 0.6) if self.settings else 0.6
            )
            scroll_count = getattr(self.settings, "scrape_scroll_count", 2) if self.settings else 2
            timeout_s = (
                getattr(self.settings, "request_timeout_seconds", 30.0) if self.settings else 30.0
            )
            probe_limit = getattr(self.settings, "fallback_probe_pages", 2) if self.settings else 2
            suspect_limit = getattr(
                self.settings, "suspect_block_bytes", DEFAULT_SUSPECT_BLOCK_BYTES
            )
            save_every = getattr(self.settings, "save_every_category_urls", 10)
            for entry in store_entries:
                if probe_reason:
                    break
                if self.guard.is_stopped(store_name):
                    stopped_skips += 1
                    continue
                if entry.lastmod and self.guard.should_skip_unchanged(
                    store_name, entry.url, entry.lastmod
                ):
                    logger.info(
                        "[%s] Skipping %s: sitemap lastmod %s is not newer than the last good fetch",
                        store_name,
                        entry.url,
                        entry.lastmod,
                    )
                    continue
                if store_name in self.proxies and not await self.robots_checker.is_allowed(
                    entry.url
                ):
                    logger.info(
                        "[%s] Skipping %s: robots.txt disallows it (proxy in use)",
                        store_name,
                        entry.url,
                    )
                    continue
                logger.info("Scraping products for %s at %s", store_name, entry.url)
                batch = await scraper.scrape(
                    page,
                    entry.url,
                    entry.tags,
                    dump_html=self.dump_item_html,
                    page_wait_seconds=page_wait,
                    scroll_delay_seconds=scroll_delay,
                    scroll_count=scroll_count,
                    timeout_ms=timeout_s * 1000,
                    debug_dir=self.debug_dir,
                    html_sink=self.html_sink,
                    max_pages=self.max_pages.get(store_name, 1),
                    guard=self.guard,
                    suspect_block_bytes=suspect_limit,
                )
                logger.info("Found %d products at %s", len(batch), entry.url)
                add_name_types(batch, store_name, entry.url, entry.tags)
                if batch:
                    if saver is None:
                        self.guard.mark_category_fetched(entry.url)
                    else:
                        saver.category_scraped(entry.url)
                elif not self.guard.is_stopped(store_name):
                    # Read and empty. A page a block or the budget stopped is not marked.
                    self.guard.mark_category_tried(entry.url)
                if batch and getattr(scraper, "shopify_size_feed", False) is True:
                    if feed_sizes is None:
                        feed_sizes = await read_size_feed(
                            page,
                            store_name,
                            scraper.base_url,
                            self.guard,
                            self.robots_checker,
                            page_wait,
                            timeout_s * 1000,
                            suspect_limit,
                        )
                    add_feed_sizes(batch, feed_sizes)
                products.extend(batch)
                stats.urls_scraped += 1
                if saver is not None and stats.urls_scraped % save_every == 0:
                    default = self.default_genders.get(store_name)
                    await saver.save(_prepare(products, scraper, check, default)[0])
                if is_fallback and probe_limit > 0:
                    empty_in_a_row = 0 if batch else empty_in_a_row + 1
                    if empty_in_a_row >= probe_limit:
                        probe_reason = (
                            f"no parser and no structured data on the first {empty_in_a_row} "
                            "pages; remaining pages not loaded"
                        )
                        logger.warning("[%s] Stopping: %s", store_name, probe_reason)
        except Exception as e:
            stats.error = str(e) or type(e).__name__
            raise
        finally:
            _count_links(store_name, products, stats)
            if stopped_skips:
                logger.warning(
                    "[%s] Skipped %d URLs: %s",
                    store_name,
                    stopped_skips,
                    self.guard.is_stopped(store_name),
                )
            counts = self.guard.counts.get(store_name)
            if counts is not None:
                stats.pages_fetched = counts.fetched
                stats.pages_skipped = counts.skipped
                stats.blocks = counts.blocks
                stats.stopped_reason = counts.stopped_reason
                stats.blocked = counts.blocked
                stats.slowed_delay = counts.slowed_delay
            if probe_reason and not stats.stopped_reason:
                stats.stopped_reason = probe_reason
            dropped = getattr(scraper, "cards_dropped", 0)
            stats.cards_dropped = dropped if isinstance(dropped, int) else 0
            suspected = getattr(scraper, "suspected_blocks", 0)
            stats.suspected_blocks = suspected if isinstance(suspected, int) else 0
        if is_fallback and not products and not stats.blocked:
            logger.warning(
                "No scraper available for store: %s, no parser and no structured data (%d URLs)",
                store_name,
                len(store_entries),
            )
        products, merged_count = _prepare(
            products, scraper, check, self.default_genders.get(store_name)
        )
        has_page_stages = self.enrich_pdp or store_name in self.galleries
        if saver is not None and has_page_stages:
            await saver.save(products)  # the product page stages can take hours
        if self.enrich_pdp and products:
            await self._enrich_store(
                page,
                store_name,
                products,
                stats,
                timeout_s,
                getattr(scraper, "gallery_images", None),
            )
        if store_name in self.galleries and products:
            await self._gallery_store(store_name, products, stats)
        # The page stages add photos, so check again before the last save.
        products = check.apply(products)
        apply_size_ranges(products)  # a product page can add sizes
        stats.products = len(products)
        stats.products_with_sizes = sum(1 for p in products if p.sizes)
        _log_unknown_sizes(store_name, products)
        stats.refused_products = len(check.refused_products)
        stats.refused_photos = len(check.refused_photos)
        if stats.refused_products or stats.refused_photos:
            logger.warning(
                "[%s] Refused %d products and %d photos because of their links",
                store_name,
                stats.refused_products,
                stats.refused_photos,
            )
        if saver is not None:
            await saver.save(products, last=True)
        logger.info(
            "[%s] Merged %d duplicate products (same product on several pages); %d unique products",
            store_name,
            merged_count,
            len(products),
        )
        return products

    async def _enrich_store(
        self,
        page,
        store_name: str,
        products: list[Product],
        stats: ScrapeStats,
        timeout_s: float,
        gallery: Callable[[BeautifulSoup], list[dict]] | None = None,
    ) -> None:
        """Product page stage: same page (browser context) and same guard as the listings."""
        due = await asyncio.to_thread(self.pdp_select, products) if self.pdp_select else products
        due = sorted(due, key=lambda p: bool(p.sizes))  # no sizes first: the budget may run out
        if not due:
            logger.info("[%s] No product pages are due", store_name)
            return
        page_wait = (
            getattr(self.settings, "scrape_page_wait_seconds", 2.5) if self.settings else 2.5
        )
        enricher = PdpEnricher(
            store_name,
            self.guard,
            page_wait_seconds=page_wait,
            timeout_ms=timeout_s * 1000,
            html_sink=self.html_sink,
            gallery=gallery,
            suspect_block_bytes=getattr(
                self.settings, "suspect_block_bytes", DEFAULT_SUSPECT_BLOCK_BYTES
            ),
        )
        try:
            await enricher.enrich(page, due)
        finally:
            stats.pdp_fetched = enricher.stats.fetched
            stats.pdp_failed = enricher.stats.failed
            counts = self.guard.counts.get(store_name)
            if counts is not None:
                stats.pages_fetched = counts.fetched
                stats.pages_skipped = counts.skipped
                stats.blocks = counts.blocks
                stats.stopped_reason = counts.stopped_reason
                stats.blocked = counts.blocked
                stats.slowed_delay = counts.slowed_delay

    async def _gallery_store(
        self, store_name: str, products: list[Product], stats: ScrapeStats
    ) -> None:
        """Gallery stage: every view the image server has, after the product pages."""
        gallery = Scene7Gallery(store_name, self.galleries[store_name], self.guard)
        try:
            await gallery.run(products)
        finally:
            stats.gallery_checked = gallery.stats.checked
            stats.gallery_images = gallery.stats.images
            stats.gallery_failed = gallery.stats.failed

    async def run(
        self,
        entries: list[StoreLink],
        max_urls_per_shop: int | None = None,
        sequential: bool = False,
    ) -> list[Product]:
        """
        Scrape products for the given store entries. Entries are grouped by store.
        By default each store is scraped in parallel (one context per store, sequential within store).
        If sequential=True, stores are scraped one at a time.
        Within a store, pages never read come first in the order given, then the others with the
        oldest read first, so a run that stops early does not always leave out the same pages.
        """
        # Stable sort: it keeps the order of the stores and of the pages never read.
        store_order = {name: n for n, name in enumerate(dict.fromkeys(e.name for e in entries))}
        entries = sorted(
            entries,
            key=lambda e: (store_order[e.name], self.guard.category_last_read(e.url)),
        )
        if max_urls_per_shop is not None:
            shop_counts: dict[str, int] = defaultdict(int)
            filtered_entries = []
            for e in entries:
                if shop_counts[e.name] < max_urls_per_shop:
                    filtered_entries.append(e)
                    shop_counts[e.name] += 1
            entries = filtered_entries

        self.store_stats = {}
        self._savers = []
        if not entries:
            logger.warning("No entries to scrape")
            return []

        # Group by store name (preserve first-seen order)
        by_store: dict[str, list[StoreLink]] = defaultdict(list)
        for e in entries:
            by_store[e.name].append(e)
        per_store: list[tuple[str, list[StoreLink]]] = list(by_store.items())
        total_entries = len(entries)
        semaphore = asyncio.Semaphore(1 if sequential else self.max_concurrent_stores)

        try:
            if sequential:
                all_products = []
                for store_name, store_entries in per_store:
                    all_products.extend(
                        await self._scrape_one_store(store_name, store_entries, semaphore)
                    )
            else:
                results = await asyncio.gather(
                    *[
                        self._scrape_one_store(
                            store_name, store_entries, semaphore, wait_first=len(per_store) > 1
                        )
                        for store_name, store_entries in per_store
                    ],
                    return_exceptions=True,
                )
                all_products = []
                for (store_name, _), result in zip(per_store, results, strict=False):
                    # Not only Exception: a task cancelled on its own gives a CancelledError
                    # here. Cancelling the whole run still raises from gather.
                    if isinstance(result, BaseException):
                        reason = str(result) or type(result).__name__
                        stats = self.store_stats.setdefault(store_name, ScrapeStats())
                        stats.error = reason  # the run summary reads it
                        logger.error(
                            "[%s] Scraping failed: %s", store_name, reason, exc_info=result
                        )
                    else:
                        all_products.extend(result)
            # A last save that failed has no later save to repeat it, so try once more.
            for saver in self._savers:
                await saver.retry()
                if saver.unsaved:
                    logger.error(
                        "[%s] %d products are not saved", saver.store_name, len(saver.unsaved)
                    )
                stats = self.store_stats[saver.store_name]
                stats.saved, stats.save_failed = saver.counts()
        finally:
            self.guard.save_state()
            if self._owns_pool:
                await self.pool.close()

        logger.info(
            "Scraping complete: %d products from %d entries", len(all_products), total_entries
        )
        return all_products
