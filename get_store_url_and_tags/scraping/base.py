"""
Base scraper for product listing pages. Subclass and implement parse_html().
Use --dump-item-html to save page HTML to debug/ when writing a new parser.
"""

import asyncio

from bs4 import BeautifulSoup
from playwright.async_api import Page

from ..utils.logger import get_logger
from .product import Product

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


class BaseScraper:
    """Base class for per-store product listing parsers. Subclasses must implement parse_html()."""

    cards_dropped = 0  # incomplete cards dropped by this instance (read by the run summary)

    def __init__(self, store_name: str):
        self.store_name = store_name
        self.base_url = ""  # e.g. https://www.ae.com for resolving relative links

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
    ) -> list[Product]:
        """
        Navigate to the category URL, wait for content, then parse HTML into Product list.
        If dump_html is True, saves HTML to debug/<safe_url>-dump.html for parser development.
        """
        logger.info(f"[{self.store_name}] Navigating to {url} ...")

        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            logger.info(
                f"[{self.store_name}] Page loaded. Waiting for any bot checks to complete..."
            )
            await asyncio.sleep(page_wait_seconds)
            # Wait for product grid if scraper defines a selector (e.g. JS-rendered catalog)
            ready_selector = self.content_ready_selector()
            if ready_selector:
                try:
                    logger.info(
                        f"[{self.store_name}] Waiting for content selector: {ready_selector!r}"
                    )
                    await page.wait_for_selector(ready_selector, timeout=15000)
                except Exception as e:
                    logger.warning(
                        f"[{self.store_name}] Timeout or error waiting for selector: {e}"
                    )
            # Add some scrolling to seem human
            for _ in range(scroll_count):
                await page.mouse.wheel(0, 500)
                await asyncio.sleep(scroll_delay_seconds)

            logger.info(f"[{self.store_name}] Fetching page content ...")
            html = await page.content()
            logger.info(
                f"[{self.store_name}] Content received (%d bytes), parsing HTML ...", len(html)
            )

            if dump_html:
                import urllib.parse
                from pathlib import Path

                debug_dir = Path("debug")
                debug_dir.mkdir(exist_ok=True)  # noqa: ASYNC240 (debug dump on failure path)
                safe_url = urllib.parse.quote_plus(url)
                dump_path = debug_dir / f"{safe_url}-dump.html"
                dump_path.write_text(html, encoding="utf-8")
                logger.info(f"[{self.store_name}] Dumped HTML to {dump_path}")

            soup = BeautifulSoup(html, "html.parser")
            logger.info(f"[{self.store_name}] Calling parse_html ...")
            products = self.parse_html(soup, tags)
            logger.info(f"[{self.store_name}] parse_html returned %d products", len(products))
            return self._drop_incomplete(products, url)
        except Exception as e:
            logger.error(f"[{self.store_name}] Failed to scrape {url}: {e}")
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
                f"[{self.store_name}] Dropped %d incomplete cards on {url} (%s)",
                sum(drops.values()),
                detail,
            )
        return kept

    def parse_html(self, soup: BeautifulSoup, tags: list[str]) -> list[Product]:
        """
        Parse product listing HTML into Product objects. Implement in each store scraper.
        tags are the category tags (e.g. from breadcrumbs) to attach to each product.
        """
        raise NotImplementedError
