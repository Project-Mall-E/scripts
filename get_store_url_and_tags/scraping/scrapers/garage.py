"""Garage (garageclothing.com) product listing scraper.

A category page shows 36 tiles and a "Show More" button that adds the next 36 to the same grid,
so paging is done by `load_more`. The tile is itself the product link. Each colour is its own tile.

The page replaces every price with a grey placeholder while it refreshes prices, soon after it opens
and after each "Show More". A page read at that moment has no prices, so `wait_until_settled` waits.

A category with few or no products also shows a "Trending now" carousel of about 20 products that do
not belong to it. Only tiles in the category's own grid are read.
"""

from bs4 import BeautifulSoup
from bs4.element import Tag
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from ...utils.logger import get_logger
from ...utils.urls import abs_url
from ..card_scraper import CardScraper

logger = get_logger(__name__)

STORE_NAME = "Garage"
TILE = '[data-testid="product-tile"]'
GRID_TILE = f'[data-testid^="sf-product-tile-"] {TILE}'
EMPTY_CATEGORY = '[data-testid="sf-product-empty-list-page"]'
SHOW_MORE = '[data-testid="plp-items-counter"] ~ button:text-is("Show More")'
PRICE_PLACEHOLDER = '[data-testid="sf-product-tile-pricing-and-promotions-skeleton"]'
LOAD_TIMEOUT_MS = 15000


class GarageScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.garageclothing.com"

    card_selectors = [GRID_TILE]
    name_selectors = ['[data-testid="product-name"]']
    price_selectors = ['[data-testid="product-price"]']
    ready_selector = TILE  # any tile: an empty category shows only the carousel

    def is_normal_end(self, soup: BeautifulSoup) -> bool:
        """The site keeps pages for categories that have no products now."""
        return soup.select_one(EMPTY_CATEGORY) is not None

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the struck-through price in front of it when there is one."""
        current = super().extract_price(card)
        # Despite its name, this element holds the price before the discount.
        was = card.select_one('s[data-testid="product-discount-price"]')
        if current is None or was is None:
            return current
        return f"{was.get_text(strip=True)} {current}".strip()

    def extract_link(self, card: Tag) -> str | None:
        href = card.get("href")
        return abs_url(href, self.base_url) if isinstance(href, str) else None

    async def wait_until_settled(self, page) -> None:
        """Wait until no tile shows a price placeholder. Goes on after the timeout: tiles that
        still have no price are dropped and counted."""
        try:
            await page.wait_for_function(
                "(sel) => !document.querySelector(sel)",
                arg=PRICE_PLACEHOLDER,
                timeout=LOAD_TIMEOUT_MS,
            )
        except PlaywrightTimeoutError:
            logger.warning("[%s] Prices were still loading when the page was read", STORE_NAME)

    async def load_more(self, page, scroll_delay_seconds: float = 0.6) -> bool:
        """Click "Show More" and wait for new tiles.

        Returns False when there is no enabled button (the last page) or no tile was added in time.
        """
        button = page.locator(SHOW_MORE).first
        if await button.count() == 0 or await button.is_disabled():
            return False
        before = await page.locator(GRID_TILE).count()
        await button.scroll_into_view_if_needed()
        await button.click()
        try:
            await page.wait_for_function(
                "([tile, n]) => document.querySelectorAll(tile).length > n",
                arg=[GRID_TILE, before],
                timeout=LOAD_TIMEOUT_MS,
            )
        except PlaywrightTimeoutError:
            return False
        return True
