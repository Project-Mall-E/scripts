"""Buck Mason (buckmason.com) product listing scraper.

One page load holds every product of a category, so there is no paging. A category page draws
one card for each style; the "mens-all" and "womens-all" pages draw one for each color. Each
color has its own address, which is the product's link.

A size button is marked when that size is in stock. A card with no marked button was seen for
a product that its own page showed as in stock, so such a card says nothing about stock and no
sizes are read from it.

The site sells its own brand. Every listed page names its group in its address. Each product
gets the type that its name states, and its page's type only when the name states none.
"""

import re

from bs4 import BeautifulSoup
from bs4.element import Tag

from ...models import Product
from ...tagging import TagNormalizer
from ...tagging.size_ranges import name_types
from ...tagging.vocabulary import TAG_VOCABULARY
from ..card_scraper import CardScraper

STORE_NAME = "BuckMason"
CARD = 'article[class*="tile-module--tile"]'
TITLE = 'a[class*="tile_title"]'
SIZE_BUTTON = 'button[aria-label^="Add size"]'
# The class that the site puts on the button of a size that is in stock.
IN_STOCK = "true"

# Words that the shared name reader reads wrongly ("Dress Sock", "Shirt Jacket") or not at
# all. The first pattern that matches wins.
_STYLE_TYPES = tuple(
    (re.compile(pattern, re.IGNORECASE), types)
    for pattern, types in (
        # Only the last word: a "Cap Sleeve Tee" is not a cap, nor is a "Boot Cut Jean" a boot.
        (
            r"(?<!-)\b(?:socks?|belt|tie|scarf|bandana|beanie|cap|hat|ring|cuff|charm|candle|"
            r"sunglasses)$",
            ["Accessories"],
        ),
        (r"\b(?:tote|bag|case|passporter|wallet)$", ["Bags"]),
        (r"\b(?:huarache|loafer|boot|shoe|slip on)$", ["Shoes"]),
        (r"\bboxer short\b", ["Underwear"]),
        (r"\b(?:chino(?: ii)?|dungaree|sweatpant|p13's)$", ["Bottoms"]),
        (r"\b(?:bomber|topcoat|peacoat|balmacaan|sportcoat)\b", ["Outerwear"]),
        (r"\b(?:workshirt|button down|flannel|big oxford)$", ["Tops"]),
        # A "crew" is a sweater, a T-shirt or a knit top, as its cloth says.
        (
            r"\b(?:cashmere|wool|alpaca|seafarer|terry|interloop|herdsman|yuma hemp)\b"
            r".*\b(?:crew|crewneck|turtleneck|v-neck|zip|mock neck|roll neck)$",
            ["Sweaters"],
        ),
        (
            r"(?:\b(?:sweatshirt|quarter[- ]zip|full[- ]zip|mock neck|roll neck|cowichan|"
            r"turtleneck))$",
            ["Sweaters"],
        ),
        (r"\b(?:thermal|rib|rugby)\b.*\b(?:crew|bateau)$", ["Tops"]),
        (r"\b(?:pima|slub|seaport)\b.*\bcrew$", ["T-Shirts"]),
    )
)
# The page tags that name a kind of goods. "Activewear" says what a thing is for, so it stays.
_PAGE_TYPE_TAGS = frozenset(TAG_VOCABULARY["category"]) - {"Activewear"}


def _types(name: str) -> list[str]:
    """The clothing types that a product name states, or none."""
    for pattern, types in _STYLE_TYPES:
        if pattern.search(name):
            return types
    return name_types(name)


def _product_tags(name: str, page_tags: list[str]) -> list[str]:
    """The page's tags, with the type that the name states in place of the page's type."""
    types = _types(name)
    tags = [t for t in page_tags if not (types and t in _PAGE_TYPE_TAGS)]
    return TagNormalizer().normalize([*tags, *types])


class BuckMasonScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.buckmason.com"

    card_selectors = [CARD]
    name_selectors = [TITLE]
    # A card with no title link is a picture that advertises something, not a product.
    link_selectors = [TITLE]
    price_selectors = ['div[class*="tile-module--price"]']
    ready_selector = f"{CARD} {TITLE}"
    title_noise_words = frozenset({"buck", "mason"})

    async def scrape(self, page, url: str, tags: list[str], *args, **kwargs):
        products = await super().scrape(page, url, tags, *args, **kwargs)
        for product in products:
            product.tags = _product_tags(product.item_name, tags)
            product.categories = [{"url": url, "tags": list(product.tags)}]
        return products

    def parse_html(self, soup: BeautifulSoup, tags: list[str]) -> list[Product]:
        products = super().parse_html(soup, tags)
        return [p for p in products if "gift-card" not in (p.item_link or "")]

    def extract_price(self, card: Tag) -> str | None:
        """The price without the space after the currency sign ("$ 278")."""
        price = super().extract_price(card)
        return re.sub(r"\$\s+", "$", price) if price else None

    def extract_sizes(self, card: Tag) -> list[dict]:
        buttons = card.select(SIZE_BUTTON)
        sizes = [
            {"label": b.get_text(strip=True), "in_stock": IN_STOCK in (b.get("class") or [])}
            for b in buttons
        ]
        return sizes if any(s["in_stock"] for s in sizes) else []
