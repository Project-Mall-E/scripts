"""American Eagle product listing scraper."""

import asyncio

from ..card_scraper import CardScraper

STORE_NAME = "AmericanEagle"


class AmericanEagleScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.ae.com"

    card_selectors = ['div[data-qa="product-card"]', 'div[class*="product-tile" i]']
    name_selectors = ["h3", "h2", 'div[class*="name" i]']
    price_selectors = [
        'div[data-qa="price"]',
        '[data-testid="sale-price"]',
        '[data-testid="list-price"]',
        'span[class*="price" i]',
        'div[class*="price" i]',
    ]
    image_attrs = ("src",)
    # Strip from title tokenization only; listing tiles often have no color/fit nodes.
    title_noise_words = frozenset({"ae", "aerie"})

    async def load_more(self, page, scroll_delay_seconds: float = 0.6) -> bool:
        """AE loads the next 30 products when the page is scrolled to the bottom."""
        for _ in range(4):
            await page.mouse.wheel(0, 4000)
            await asyncio.sleep(scroll_delay_seconds)
        return True
