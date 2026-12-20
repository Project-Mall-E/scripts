"""Carhartt product listing scraper.

The category page is an Angular grid of `car-product-grid-item` cards. It shows 24 products
and a "See N more" button that appends the next products to the same grid, so paging clicks
that button (a direct page URL is not needed). The price is a single amount or a range such
as "$129.99 — $139.99"; the lower amount is read as the current price.
"""

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from ..card_scraper import CardScraper

STORE_NAME = "Carhartt"
CARD = ".car-product-grid-item"
MORE_BUTTON = ".show-more-btn button"


def _is_product_photo(url: str) -> bool:
    return "Warmth_Rating" not in url and ".svg" not in url


class CarharttScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.carhartt.com"

    card_selectors = [CARD]
    name_selectors = [".product-name-label", "h2"]
    price_selectors = [".product-price", ".price-range"]
    link_selectors = ["a.product-name-link", "a.cx-product-image-container"]
    ready_selector = CARD
    # Skip the warmth-rating badge and the icon SVGs; keep the product photos.
    image_keep = staticmethod(_is_product_photo)  # type: ignore[assignment]

    async def load_more(self, page, scroll_delay_seconds: float = 0.6) -> bool:
        """Click "See N more" and wait until the grid holds more cards than before."""
        button = page.locator(MORE_BUTTON).first
        if await button.count() == 0 or not await button.is_visible():
            return False
        before = await page.locator(CARD).count()
        await button.scroll_into_view_if_needed()
        # A privacy banner can sit over the button and swallow a pointer click, so click via the DOM.
        await button.dispatch_event("click")
        try:
            await page.wait_for_function(
                "([sel, n]) => document.querySelectorAll(sel).length > n",
                arg=[CARD, before],
                timeout=15000,
            )
        except PlaywrightTimeoutError:
            return False
        return True
