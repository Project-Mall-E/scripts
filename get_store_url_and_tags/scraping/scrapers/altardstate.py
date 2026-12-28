"""Altar'dState product listing scraper.

The category page is a Salesforce Commerce grid of `div.product-tile` cards. Each card holds a
name link (`a.product-gtm-name`), a price in `.sales .value` (the current price; a marked-down
item keeps its old price in a separate element that is not read here) and lazy-loaded images.
Each card also has one swatch per size, marked "selectable" or, when sold out, "unselectable".
The page repeats the same grid three times (78 cards for 26 products), so only the first card
for each product id is kept.
"""

from bs4.element import Tag

from ...tagging.sizes import merge_sizes
from ..card_scraper import CardScraper

STORE_NAME = "Altar'dState"
CARD = "div.js-product-tile"


class AltardstateScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.altardstate.com"

    card_selectors = [CARD]
    name_selectors = ["a.product-gtm-name", "a.product-gtm-images"]
    price_selectors = [".product-tile-pricing-section .sales .value", ".sales .value"]
    link_selectors = ["a.product-gtm-name", "a.product-gtm-images"]
    image_attrs = ("src", "data-src")
    ready_selector = CARD

    def extract_sizes(self, card: Tag) -> list[dict]:
        pairs = []
        for swatch in card.select(".size-swatch-section .size-value"):
            classes = list(swatch.get_attribute_list("class"))
            in_stock = (
                True if "selectable" in classes else False if "unselectable" in classes else None
            )
            pairs.append((swatch.get_text(strip=True), in_stock))
        return merge_sizes(pairs)

    def find_cards(self, soup):
        seen: set[str] = set()
        cards = []
        for card in super().find_cards(soup):
            product_id = card.get("data-wishlist-pid") or card.get("data-pid")
            if isinstance(product_id, str):
                if product_id in seen:
                    continue
                seen.add(product_id)
            cards.append(card)
        return cards
