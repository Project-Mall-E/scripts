"""Nike product listing scraper.

A card's title alone is too short ("Nike Solo Fleece"), so the name is the title and the
subtitle. A marked-down card shows the current price and the original (struck out) one.

The grid adds 24 products each time the page is scrolled near its end, and it may then hold a
card more than once: BaseScraper.scrape keeps one product per link. The browser can hold the page at
the spot it scrolled to while the grid grows, so load_more goes to the top first.

Image links hold commas, so only the `src` of the card's main image is read: the shared reader
splits `srcset` on commas and would save broken links. Gift cards sit in clothing grids and are
skipped.

Launch products (links to `/launch/r/...` and not `/t/...`) stay in the list: Nike shows them
in the clothing grid with a name, a price and a link that opens, like any other product.
"""

import asyncio

from bs4 import BeautifulSoup
from bs4.element import Tag
from playwright.async_api import Page
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from ...utils.urls import abs_url
from ..card_scraper import CardScraper

STORE_NAME = "Nike"

CARD = 'div[data-testid="product-card"]'
CARD_LINK = 'a[data-testid="product-card__link-overlay"]'
SCROLL_MARGIN = 1200  # pixels above the end of the page; the grid loads the next products there
LOAD_TIMEOUT_MS = 10000

_LINKS_JS = f"() => Array.from(document.querySelectorAll('{CARD_LINK}'), a => a.href)"
_NEW_LINK_JS = f"""seen => {{
    const known = new Set(seen);
    return Array.from(document.querySelectorAll('{CARD_LINK}')).some(a => !known.has(a.href));
}}"""


class NikeScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.nike.com"

    card_selectors = [CARD]
    name_selectors = [".product-card__title"]
    price_selectors = [".product-price.is--current-price"]
    link_selectors = [CARD_LINK]
    ready_selector = '[data-testid="product-card__price"]'

    def find_cards(self, soup: BeautifulSoup) -> list[Tag]:
        return [
            c for c in super().find_cards(soup) if "/GIFTCARD-" not in (self.extract_link(c) or "")
        ]

    def extract_images(self, card: Tag) -> list[str]:
        image = card.select_one("img.product-card__hero-image")
        src = str(image.get("src") or "") if image else ""
        url = abs_url(src, self.base_url) if src and not src.startswith("data:") else None
        return [url] if url else []

    def extract_name(self, card: Tag) -> str | None:
        title = card.select_one(".product-card__title")
        if title is None or not title.get_text(strip=True):
            return None
        parts = [title, card.select_one(".product-card__subtitle")]
        return " ".join(p.get_text(" ", strip=True) for p in parts if p).strip()

    def extract_price(self, card: Tag) -> str | None:
        """ "$original $current", or only the current price."""
        current = card.select_one(".product-price.is--current-price")
        if current is None or not current.get_text(strip=True):
            return None
        original = card.select_one(".product-price.is--striked-out")
        prices = [original, current]
        return " ".join(p.get_text(strip=True) for p in prices if p)

    async def load_more(self, page: Page, scroll_delay_seconds: float = 0.6) -> bool:
        """Scroll near the end of the page and wait for a product that was not there before.

        Returns False when none appears in time, which is the end of the list.
        """
        seen = await page.evaluate(_LINKS_JS)
        # The browser can keep the page at this spot while the grid grows, and a scroll to where
        # it already is loads nothing. So go up first.
        await page.evaluate("() => window.scrollTo(0, 0)")
        await asyncio.sleep(scroll_delay_seconds)
        await page.evaluate(
            f"() => window.scrollTo(0, document.body.scrollHeight - {SCROLL_MARGIN})"
        )
        try:
            await page.wait_for_function(_NEW_LINK_JS, arg=seen, timeout=LOAD_TIMEOUT_MS)
        except PlaywrightTimeoutError:
            return False
        return True
