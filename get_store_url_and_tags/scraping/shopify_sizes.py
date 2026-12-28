"""Sizes and stock from a Shopify store's public product feed.

`/products.json?limit=250&page=N` lists every product with its options and variants, so one page
load gives the sizes of up to 250 products and no product page is needed. The feed is read once
per store run, behind the crawl guard, and only when robots.txt allows it.
"""

import asyncio
import json
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup
from playwright.async_api import Error as PlaywrightError

from ..filters.robots_checker import RobotsChecker
from ..models import Product
from ..tagging.sizes import merge_sizes
from ..utils.crawl_guard import CrawlGuard, StoreStopped, domain_of, loaded_page_block_reason
from ..utils.logger import get_logger

logger = get_logger(__name__)

FEED_LIMIT = 250  # the largest page Shopify gives
MAX_FEED_PAGES = 100  # 25,000 products; Shopify refuses to page further
# "taglia" is Italian for size; one store names a few of its size options that way.
_SIZE_OPTIONS = ("size", "taglia")


def product_handle(link: str | None) -> str | None:
    """The Shopify handle in a product link, or None."""
    _, found, rest = urlsplit(link or "").path.partition("/products/")
    return unquote(rest.strip("/").split("/")[0]).lower() or None if found else None


def variant_sizes(product: dict) -> list[dict]:
    """Sizes of one feed product, a size in stock when any of its variants (colours) is."""
    position = next(
        (
            option.get("position")
            for option in product.get("options") or []
            if str(option.get("name") or "").strip().lower() in _SIZE_OPTIONS
        ),
        None,
    )
    if position is None:
        return []
    pairs = []
    for variant in product.get("variants") or []:
        label = variant.get(f"option{position}")
        if isinstance(label, str):
            available = variant.get("available")
            pairs.append((label, available if isinstance(available, bool) else None))
    return merge_sizes(pairs)


def feed_products(html: str) -> list[dict] | None:
    """The products of a feed page (the browser shows its JSON in a <pre>), else None."""
    pre = BeautifulSoup(html, "html.parser").find("pre")
    if pre is None:
        return None
    try:
        data = json.loads(pre.get_text())
    except ValueError:
        return None
    products = data.get("products") if isinstance(data, dict) else None
    return products if isinstance(products, list) else None


async def read_size_feed(
    page,
    store_name: str,
    base_url: str,
    guard: CrawlGuard,
    robots_checker: RobotsChecker,
    page_wait_seconds: float,
    timeout_ms: float,
    suspect_block_bytes: int,
) -> dict[str, list[dict]]:
    """Product handle -> sizes for the whole store. A refusal, a block, a used-up budget or a
    failed page ends the read, and what was read up to then is returned."""
    sizes: dict[str, list[dict]] = {}
    for number in range(1, MAX_FEED_PAGES + 1):
        url = f"{base_url}/products.json?limit={FEED_LIMIT}&page={number}"
        if not await robots_checker.is_allowed(url):
            logger.warning("[%s] robots.txt disallows the size feed %s", store_name, url)
            break
        try:
            html = await _load(
                page,
                store_name,
                url,
                guard,
                page_wait_seconds,
                timeout_ms,
                suspect_block_bytes,
            )
        except StoreStopped as e:
            logger.warning("[%s] Size feed stopped: %s", store_name, e.reason)
            break
        except (PlaywrightError, TimeoutError, OSError) as e:
            logger.warning("[%s] Size feed page %s failed: %s", store_name, url, e)
            break
        products = feed_products(html)
        if products is None:
            logger.warning("[%s] Not a product feed: %s", store_name, url)
            break
        # A page can hold fewer than the limit and not be the last: only an empty page ends it.
        if not products:
            break
        for product in products:
            handle = str(product.get("handle") or "").lower()
            if handle:
                sizes[handle] = variant_sizes(product)
    logger.info(
        "[%s] Size feed: %d products, %d with sizes",
        store_name,
        len(sizes),
        sum(1 for found in sizes.values() if found),
    )
    return sizes


async def _load(
    page,
    store_name: str,
    url: str,
    guard: CrawlGuard,
    page_wait_seconds: float,
    timeout_ms: float,
    suspect_block_bytes: int,
) -> str:
    """The HTML of one feed page. A block is retried with backoff, then stops the store."""
    attempt = 0
    while True:
        await guard.before_page(store_name, domain_of(url))
        response = await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        await asyncio.sleep(page_wait_seconds)
        html = await page.content()
        title = BeautifulSoup(html[:5000], "html.parser").title
        reason = loaded_page_block_reason(
            getattr(response, "status", None),
            title.get_text() if title else None,
            html,
            suspect_block_bytes,
        )
        if not reason:
            return html
        if not await guard.backoff(store_name, attempt, reason):
            raise StoreStopped(store_name, guard.is_stopped(store_name) or reason)
        attempt += 1


def add_feed_sizes(products: list[Product], sizes: dict[str, list[dict]]) -> None:
    for product in products:
        found = sizes.get(product_handle(product.item_link) or "")
        if found:
            product.sizes = list(found)
