"""
Base scraper for product listing pages. Subclass and implement parse_html().
Use --dump-item-html to save page HTML to debug/ when writing a new parser.
"""

import asyncio
from collections.abc import Callable
from pathlib import Path

from bs4 import BeautifulSoup
from playwright.async_api import Page

from ..fixtures import (
    clean_html_for_fixture,
    dump_file_name,
    store_slug,
    write_text_safely,
)
from ..models import Product
from ..utils.crawl_guard import (
    DEFAULT_SUSPECT_BLOCK_BYTES,
    BlockedPage,
    CrawlGuard,
    StoreStopped,
    domain_of,
    loaded_page_block_reason,
)
from ..utils.logger import get_logger

logger = get_logger(__name__)


def is_complete(product: Product) -> str | None:
    """Return why a product must be dropped (no name, no price, no link), or None if it is complete."""
    if not (product.item_name or "").strip():
        return "no name"
    if not (product.price or "").strip():
        return "no price"
    link = (product.item_link or "").strip()
    if not link.lower().startswith(("http://", "https://")):
        return "no link"
    return None


SCRAPER_REGISTRY: dict[str, type["BaseScraper"]] = {}


class BaseScraper:
    """Base class for per-store product listing parsers.

    A subclass that sets `STORE_NAME` in its own body registers itself under that name (the
    name must match "name" in config/stores.json). Pass `register=False` in the class line
    to skip this, for example in tests. Subclasses implement parse_html(), or use CardScraper.
    """

    STORE_NAME: str | None = None
    BASE_URL: str = ""
    shopify_size_feed = False  # read sizes from BASE_URL/products.json (see shopify_sizes.py)
    cards_dropped = 0  # incomplete cards dropped by this instance (read by the run summary)
    suspected_blocks = 0  # small pages with 0 products (read by the run summary)
    _suspect_saved = False  # the first suspected page of this run is saved to debug/
    _last_page: tuple[int | None, str | None, int] = (None, None, 0)  # status, title, bytes

    def __init_subclass__(cls, register: bool = True, **kwargs):
        super().__init_subclass__(**kwargs)
        name = cls.__dict__.get("STORE_NAME")
        if not register or not name:
            return
        existing = SCRAPER_REGISTRY.get(name)
        if existing is not None and (existing.__module__, existing.__qualname__) != (
            cls.__module__,
            cls.__qualname__,
        ):
            raise ValueError(f"Store {name!r} is already registered by {existing.__qualname__}")
        SCRAPER_REGISTRY[name] = cls

    def __init__(self, store_name: str | None = None):
        resolved = store_name or self.STORE_NAME
        if not resolved:
            raise ValueError(f"{type(self).__name__} needs a store name or STORE_NAME")
        self.store_name = resolved
        self.base_url = self.BASE_URL  # e.g. https://www.ae.com for resolving relative links

    def content_ready_selector(self) -> str | None:
        """Optional: CSS selector to wait for before capturing HTML. Override in subclasses if content is JS-rendered."""
        return None

    def style_group_id(self, product: Product) -> str | None:
        """Id shared by every colour of one style. Default: same store and same name (case and
        spacing ignored). Override in a store scraper whose product links or SKUs say it better."""
        name = " ".join((product.item_name or "").lower().split())
        if not name:
            return None
        return f"{product.store}:{name}"

    def gallery_images(self, soup: BeautifulSoup) -> list[dict]:
        """Optional: every gallery image of a product page, in page order, as dicts with
        url, view, width and position. An empty list keeps the images from the page's JSON-LD.
        Override in a store scraper whose JSON-LD lists only one image."""
        return []

    def first_page_url(self, url: str) -> str:
        """Optional: the address to load for page 1 of a category. Products still keep `url` as
        their category. Override in a store scraper whose category page lacks a field."""
        return url

    def next_page_url(self, soup: BeautifulSoup, current_url: str) -> str | None:
        """Optional: URL of the next page of this category, or None when paging is not by URL.
        Override in a store scraper whose category pages take a URL parameter."""
        return None

    def is_normal_end(self, soup: BeautifulSoup) -> bool:
        """Optional: True when a page with 0 products is the normal end of the list, so it is not
        a suspected block. Override in a store scraper that can tell the two apart."""
        return False

    async def load_more(self, page: Page, scroll_delay_seconds: float = 0.6) -> bool:
        """Optional: load more products into the current page (scroll or "load more" button).
        Return True if an attempt was made. The loop stops when no new product appears."""
        return False

    async def wait_until_settled(self, page: Page) -> None:
        """Optional: called just before the page's HTML is read, on every page and load-more step.
        Override in a store scraper whose site swaps parts of a card for a placeholder while it
        refreshes them, so the card is not read half empty."""

    async def scrape(
        self,
        page: Page,
        url: str,
        tags: list[str],
        dump_html: bool = False,
        page_wait_seconds: float = 2.5,
        scroll_delay_seconds: float = 0.6,
        scroll_count: int = 2,
        timeout_ms: float = 30000,
        debug_dir: Path | None = None,
        html_sink: Callable[[str, str], None] | None = None,
        max_pages: int = 1,
        between_pages_seconds: float = 0.0,
        guard: CrawlGuard | None = None,
        suspect_block_bytes: int = DEFAULT_SUSPECT_BLOCK_BYTES,
    ) -> list[Product]:
        """
        Navigate to the category URL, wait for content, then parse HTML into Product list.
        Then keep going (next_page_url or load_more) until a page adds no new product or
        max_pages pages were read; a product seen twice in one category is kept once.
        With a guard, every page load waits for the guard, a block (HTTP 403/429 or a bot-check
        page) is retried with backoff and then stops the store, and a stopped store returns
        what it has.
        If dump_html is True, saves HTML to <debug_dir>/<safe name>-dump.html for parser development
        (debug_dir defaults to ./debug). html_sink(url, html) is called with the raw page HTML.
        """
        collected: list[Product] = []
        seen: set[str] = set()
        page_url = self.first_page_url(url)
        try:
            for page_number in range(1, max(1, max_pages) + 1):
                if page_number == 1:
                    soup = await self._guarded_open(
                        guard,
                        page,
                        page_url,
                        dump_html,
                        page_wait_seconds,
                        scroll_delay_seconds,
                        scroll_count,
                        timeout_ms,
                        debug_dir,
                        html_sink,
                        suspect_block_bytes,
                    )
                else:
                    await asyncio.sleep(between_pages_seconds)
                    next_url = self.next_page_url(soup, page_url)
                    if next_url and next_url != page_url:
                        page_url = next_url
                        soup = await self._guarded_open(
                            guard,
                            page,
                            page_url,
                            dump_html,
                            page_wait_seconds,
                            scroll_delay_seconds,
                            scroll_count,
                            timeout_ms,
                            debug_dir,
                            html_sink,
                            suspect_block_bytes,
                        )
                    elif await self._guarded_load_more(guard, page, page_url, scroll_delay_seconds):
                        await asyncio.sleep(page_wait_seconds)
                        await self.wait_until_settled(page)
                        html = await page.content()
                        if html_sink is not None:
                            html_sink(page_url, html)
                        soup = BeautifulSoup(html, "html.parser")
                    else:
                        break
                logger.info("[%s] Calling parse_html (page %d) ...", self.store_name, page_number)
                parsed = self.parse_html(soup, tags)
                for product in parsed:
                    product.categories = [{"url": url, "tags": list(tags)}]
                products = self._drop_incomplete(parsed, page_url)
                fresh = [p for p in products if self._first_seen(p, seen)]
                logger.info(
                    "[%s] Page %d: %d products, %d new",
                    self.store_name,
                    page_number,
                    len(products),
                    len(fresh),
                )
                if not products:
                    self._note_empty_page(page_url, suspect_block_bytes, debug_dir, soup)
                collected.extend(fresh)
                if not fresh:
                    break
            else:
                logger.info("[%s] Stopped at max_pages=%d for %s", self.store_name, max_pages, url)
            return collected
        except StoreStopped as e:
            logger.warning("[%s] Not scraping further: %s", self.store_name, e.reason)
            return collected
        except Exception as e:
            logger.error("[%s] Failed to scrape %s: %s", self.store_name, page_url, e)
            return collected

    @staticmethod
    def _first_seen(product: Product, seen: set[str]) -> bool:
        key = (product.item_link or "").strip().split("#", 1)[0].rstrip("/")
        if key in seen:
            return False
        seen.add(key)
        return True

    async def _guarded_open(
        self,
        guard,
        page,
        url,
        dump_html,
        page_wait_seconds,
        scroll_delay_seconds,
        scroll_count,
        timeout_ms,
        debug_dir,
        html_sink,
        suspect_block_bytes,
    ) -> BeautifulSoup:
        """_open_page behind the guard: wait for a slot, back off and retry on a block."""
        attempt = 0
        while True:
            if guard is not None:
                await guard.before_page(self.store_name, domain_of(url))
            try:
                return await self._open_page(
                    page,
                    url,
                    dump_html,
                    page_wait_seconds,
                    scroll_delay_seconds,
                    scroll_count,
                    timeout_ms,
                    debug_dir,
                    html_sink,
                    suspect_block_bytes,
                )
            except BlockedPage as blocked:
                if guard is None or not await guard.backoff(
                    self.store_name, attempt, blocked.reason
                ):
                    if guard is not None:
                        raise StoreStopped(
                            self.store_name, guard.is_stopped(self.store_name)
                        ) from blocked
                    raise
                attempt += 1

    async def _guarded_load_more(self, guard, page, url, scroll_delay_seconds) -> bool:
        """load_more() counts as a page load: it asks the guard first. A store that does not
        override it loads nothing, so no page of its budget is taken."""
        if type(self).load_more is BaseScraper.load_more:
            return False
        if guard is not None:
            await guard.before_page(self.store_name, domain_of(url))
        return await self.load_more(page, scroll_delay_seconds)

    async def _open_page(
        self,
        page,
        url,
        dump_html,
        page_wait_seconds,
        scroll_delay_seconds,
        scroll_count,
        timeout_ms,
        debug_dir,
        html_sink,
        suspect_block_bytes,
    ) -> BeautifulSoup:
        """Load one page, wait for content, scroll a little, hand out the HTML, return the soup."""
        logger.info("[%s] Navigating to %s ...", self.store_name, url)
        response = await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        status = getattr(response, "status", None)
        logger.info("[%s] Page loaded. Waiting for any bot checks to complete...", self.store_name)
        await asyncio.sleep(page_wait_seconds)
        ready_selector = self.content_ready_selector()
        if ready_selector:
            try:
                logger.info(
                    "[%s] Waiting for content selector: %r", self.store_name, ready_selector
                )
                await page.wait_for_selector(ready_selector, timeout=timeout_ms / 2)
            except Exception as e:
                logger.warning("[%s] Timeout or error waiting for selector: %s", self.store_name, e)
        for _ in range(scroll_count):
            await page.mouse.wheel(0, 500)
            await asyncio.sleep(scroll_delay_seconds)
        await self.wait_until_settled(page)
        html = await page.content()
        logger.info("[%s] Content received (%d bytes)", self.store_name, len(html))
        if html_sink is not None:
            html_sink(url, html)
        if dump_html:
            dump_path = write_text_safely(Path(debug_dir or "debug") / dump_file_name(url), html)
            if dump_path is None:
                logger.warning("[%s] Could not write the HTML dump for %s", self.store_name, url)
            else:
                logger.info("[%s] Dumped HTML to %s", self.store_name, dump_path)
        soup = BeautifulSoup(html, "html.parser")
        title = soup.title.get_text() if soup.title else None
        self._last_page = (status, title, len(html.encode("utf-8")))
        reason = loaded_page_block_reason(status, title, html, suspect_block_bytes)
        if reason:
            raise BlockedPage(reason)
        return soup

    def _note_empty_page(
        self, url: str, limit: int, debug_dir: Path | None, soup: BeautifulSoup
    ) -> None:
        """Log why a page gave 0 products. A page under `limit` bytes is a suspected block:
        count it and save the first one per run (cleaned) to debug/. Never stops the store.
        A normal end of the list is not warned about or counted."""
        if self.is_normal_end(soup):
            logger.info("[%s] End of the list at %s", self.store_name, url)
            return
        status, title, size = self._last_page
        clean_title = " ".join((title or "").split()) or None
        suspected = size < limit
        logger.warning(
            "[%s] 0 products on %s: HTTP status %s, title %r, %d bytes%s",
            self.store_name,
            url,
            status,
            clean_title,
            size,
            " (suspected block page)" if suspected else "",
        )
        if not suspected:
            return
        self.suspected_blocks += 1
        if self._suspect_saved:
            return
        self._suspect_saved = True
        path = Path(debug_dir or "debug") / f"{store_slug(self.store_name)}-suspected-block.html"
        saved = write_text_safely(path, clean_html_for_fixture(str(soup)))
        if saved is None:
            logger.warning(
                "[%s] Could not save the suspected block page to %s", self.store_name, path
            )
        else:
            logger.warning(
                "[%s] Saved the first suspected block page to %s", self.store_name, saved
            )

    def _drop_incomplete(self, products: list[Product], url: str) -> list[Product]:
        """Keep only products with a name, a price and an absolute http(s) link; log what was dropped."""
        kept: list[Product] = []
        drops: dict[str, int] = {}
        for p in products:
            reason = is_complete(p)
            if reason is None:
                kept.append(p)
            else:
                drops[reason] = drops.get(reason, 0) + 1
        self.cards_dropped += sum(drops.values())
        if drops:
            detail = ", ".join(f"{n} {r}" for r, n in drops.items())
            logger.warning(
                "[%s] Dropped %d incomplete cards on %s (%s)",
                self.store_name,
                sum(drops.values()),
                url,
                detail,
            )
        return kept

    def parse_html(self, soup: BeautifulSoup, tags: list[str]) -> list[Product]:
        """
        Parse product listing HTML into Product objects. Implement in each store scraper.
        tags are the category tags (e.g. from breadcrumbs) to attach to each product.
        """
        raise NotImplementedError
