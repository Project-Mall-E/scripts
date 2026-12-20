"""
Base scraper for product listing pages. Subclass and implement parse_html().
Use --dump-item-html to save page HTML to debug/ when writing a new parser.
"""

import asyncio
from collections.abc import Callable
from pathlib import Path

from bs4 import BeautifulSoup
from playwright.async_api import Page

from ..fixtures import dump_file_name, write_text_safely
from ..models import Product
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
    cards_dropped = 0  # incomplete cards dropped by this instance (read by the run summary)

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
    ) -> list[Product]:
        """
        Navigate to the category URL, wait for content, then parse HTML into Product list.
        If dump_html is True, saves HTML to <debug_dir>/<safe name>-dump.html for parser development
        (debug_dir defaults to ./debug). html_sink(url, html) is called with the raw page HTML.
        """
        logger.info("[%s] Navigating to %s ...", self.store_name, url)

        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            logger.info(
                "[%s] Page loaded. Waiting for any bot checks to complete...",
                self.store_name,
            )
            await asyncio.sleep(page_wait_seconds)
            # Wait for product grid if scraper defines a selector (e.g. JS-rendered catalog)
            ready_selector = self.content_ready_selector()
            if ready_selector:
                try:
                    logger.info(
                        "[%s] Waiting for content selector: %r",
                        self.store_name,
                        ready_selector,
                    )
                    await page.wait_for_selector(ready_selector, timeout=timeout_ms / 2)
                except Exception as e:
                    logger.warning(
                        "[%s] Timeout or error waiting for selector: %s",
                        self.store_name,
                        e,
                    )
            # Add some scrolling to seem human
            for _ in range(scroll_count):
                await page.mouse.wheel(0, 500)
                await asyncio.sleep(scroll_delay_seconds)

            logger.info("[%s] Fetching page content ...", self.store_name)
            html = await page.content()
            logger.info(
                "[%s] Content received (%d bytes), parsing HTML ...", self.store_name, len(html)
            )

            if html_sink is not None:
                html_sink(url, html)
            if dump_html:
                dump_path = write_text_safely(
                    Path(debug_dir or "debug") / dump_file_name(url), html
                )
                if dump_path is None:
                    logger.warning("[%s] Could not write the HTML dump for %s", self.store_name, url)
                else:
                    logger.info("[%s] Dumped HTML to %s", self.store_name, dump_path)

            soup = BeautifulSoup(html, "html.parser")
            logger.info("[%s] Calling parse_html ...", self.store_name)
            products = self.parse_html(soup, tags)
            for product in products:
                product.categories = [{"url": url, "tags": list(tags)}]
            logger.info("[%s] parse_html returned %d products", self.store_name, len(products))
            return self._drop_incomplete(products, url)
        except Exception as e:
            logger.error("[%s] Failed to scrape %s: %s", self.store_name, url, e)
            return []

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
