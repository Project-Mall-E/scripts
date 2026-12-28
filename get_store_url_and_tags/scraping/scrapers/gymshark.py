"""Gymshark (gymshark.com) product listing scraper.

A category page shows 60 products and adds the next 60 to the same grid when its "Load more"
button scrolls into view, so paging is done by `load_more`.

Only the cards that sit directly in the grid are read: the grid also holds an advert card and a
carousel of picked products. Each colour is its own card.

Sizes and their stock come from the page's `__NEXT_DATA__`, which holds the first 60 products
only; products added by "Load more" get no sizes.

Class names end in a random part that changes with each release of the site, so selectors match
the start of a class name only.
"""

import asyncio
import re
from urllib.parse import urlsplit, urlunsplit

from bs4 import BeautifulSoup
from bs4.element import Tag
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from ...models import Product
from ...tagging.sizes import merge_sizes
from ..card_scraper import CardScraper
from ..shopify_sizes import product_handle
from ..structured import extract_embedded_json

STORE_NAME = "Gymshark"
GRID_CARD = '[data-product-grid] > article[data-testid^="plp-productCard"]'
PAGINATION = '[class*="pagination_pagination__"]'
LOAD_MORE = f'{PAGINATION} button:has-text("Load more")'
NO_RESULTS = '[data-testid="plp-noResultsFound-read"]'
LOAD_TIMEOUT_MS = 15000

# A product opened from a collection has the collection in its path; robots.txt forbids that form.
_COLLECTION_PREFIX_RE = re.compile(r"/collections/.+(?=/products/)")
_AMOUNT_RE = re.compile(r"\$\s?\d[\d.,]*")
# The image server takes the width from the file name (`..._3840x.jpg`).
_IMAGE_WIDTH_RE = re.compile(r"_\d+x(?=\.\w+(?:\?|$))")
IMAGE_WIDTH = 1080


def _amount(card: Tag, selector: str) -> str | None:
    """The amount in a price element, without its screen-reader label ("Sale Price:")."""
    element = card.select_one(selector)
    found = _AMOUNT_RE.search(element.get_text(" ", strip=True)) if element else None
    return found.group() if found else None


def _page_sizes(soup: BeautifulSoup) -> dict[str, list[dict]]:
    """Product handle -> sizes, from the products the page's own data lists."""
    node = extract_embedded_json(soup, "__NEXT_DATA__")
    for key in ("props", "pageProps", "ssrQuery", "hits"):
        node = node.get(key) if isinstance(node, dict) else None
    sizes = {}
    for hit in node if isinstance(node, list) else []:
        pairs = [
            (str(size["size"]), size["inStock"] if isinstance(size.get("inStock"), bool) else None)
            for size in hit.get("availableSizes") or []
            if size.get("size")
        ]
        if hit.get("handle") and pairs:
            sizes[str(hit["handle"]).lower()] = merge_sizes(pairs)
    return sizes


class GymsharkScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.gymshark.com"

    card_selectors = [GRID_CARD]
    name_selectors = ["h4"]
    link_selectors = ['a[href*="/products/"]']
    ready_selector = f"{GRID_CARD} h4, {NO_RESULTS}"
    image_attrs = ("src",)  # srcset repeats the same photo at some twenty widths

    def parse_html(self, soup: BeautifulSoup, tags: list[str]) -> list[Product]:
        products = super().parse_html(soup, tags)
        sizes = _page_sizes(soup)
        for product in products:
            product.sizes = list(sizes.get(product_handle(product.item_link) or "", []))
        return products

    def is_normal_end(self, soup: BeautifulSoup) -> bool:
        """The site keeps pages for categories that have no products now."""
        return soup.select_one(NO_RESULTS) is not None

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the price before the discount in front of it when there is one."""
        current = _amount(card, '[class*="product-price_product-price"]')
        was = _amount(card, '[class*="product-price_compare-at-price"]')
        if current is None or was is None:
            return current
        return f"{was} {current}"

    def extract_images(self, card: Tag) -> list[str]:
        """One URL per photo, at a width that suits a phone screen."""
        urls = super().extract_images(card)
        return [_IMAGE_WIDTH_RE.sub(f"_{IMAGE_WIDTH}x", url) for url in urls]

    def extract_link(self, card: Tag) -> str | None:
        """The plain /products/ URL, without a collection in the path or a query."""
        link = super().extract_link(card)
        if not link:
            return None
        parts = urlsplit(link)
        path = _COLLECTION_PREFIX_RE.sub("", parts.path)
        return urlunsplit((parts.scheme, parts.netloc, path, "", ""))

    async def load_more(self, page, scroll_delay_seconds: float = 0.6) -> bool:
        """Scroll to the "Load more" button and wait for the next products.

        Returns False when there is no "Load more" button (the last page) or no card was added
        in time.
        """
        if await page.locator(LOAD_MORE).count() == 0:
            return False
        before = await page.locator(GRID_CARD).count()
        # Step away first: a button that is already in view does not count as scrolled into view.
        await page.mouse.wheel(0, -600)
        await asyncio.sleep(scroll_delay_seconds)  # wheel() returns before the page has moved
        await page.locator(LOAD_MORE).first.scroll_into_view_if_needed()
        try:
            await page.wait_for_function(
                "([card, n]) => document.querySelectorAll(card).length > n",
                arg=[GRID_CARD, before],
                timeout=LOAD_TIMEOUT_MS,
            )
        except PlaywrightTimeoutError:
            return False
        return True
