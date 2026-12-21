"""American Eagle product listing scraper."""

import asyncio

from ...models import Product
from ..card_scraper import CardScraper
from ..scene7 import sku_from_link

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
    # Strip from title tokenization only; listing tiles often have no color/fit nodes.
    title_noise_words = frozenset({"ae", "aerie"})

    def extract_price(self, card):
        """A marked-down tile holds the sale price and the list price in separate elements: save
        both, list price first, so that the parser reads it as the original price."""
        old = card.select_one('[data-testid="list-price"]')
        new = card.select_one('[data-testid="sale-price"]')
        if old is None or new is None:
            return super().extract_price(card)
        return f"{old.get_text(strip=True)} {new.get_text(strip=True)}"

    async def load_more(self, page, scroll_delay_seconds: float = 0.6) -> bool:
        """AE loads the next 30 products when the page is scrolled to the bottom."""
        for _ in range(4):
            await page.mouse.wheel(0, 4000)
            await asyncio.sleep(scroll_delay_seconds)
        return True

    def style_group_id(self, product: Product) -> str | None:
        """AE links end in `<style>_<style>_<colour>` (`2171_5524_100`): the style is the first two parts."""
        sku = sku_from_link(product.item_link)
        parts = sku.split("_") if sku else []
        if len(parts) >= 3:
            return f"{product.store}:{'_'.join(parts[:2])}"
        return super().style_group_id(product)
