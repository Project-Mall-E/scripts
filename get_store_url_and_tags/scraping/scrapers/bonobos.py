"""Bonobos (bonobos.com) product listing scraper.

A category page draws up to 100 cards and a page control that reads "1 of 2". The address
"?page=2" opens the next page, so the parser never clicks. Each card is one colour of a product
and has its own link; its `?color=` part repeats what the path says, so it is left out.

A card can show a second, lower price that needs a discount code ("$41.40 (extra 40% Off)").
It is not read.

Many products are on a sale page and on no category page. "final-sale" names no clothing type, so
there each product gets the type that its name states. "sale-shorts-swim" names two types, so
there a product keeps only the one its name supports.
"""

import re
from urllib.parse import urlsplit, urlunsplit

from bs4 import BeautifulSoup
from bs4.element import Tag

from ...models import Product
from ...tagging import TagNormalizer
from ...tagging.size_ranges import name_types
from ...tagging.vocabulary import TAG_VOCABULARY
from ..card_descriptions import merge_unique_word_lists, unique_words_from_texts
from ..card_scraper import CardScraper
from ..images import collect_image_urls
from ..parsing import parse_price

STORE_NAME = "Bonobos"
CARD = "div.product-card:has(.constructor-card)"
GRID = ".constructor-product-grid"
PAGE_CONTROL = ".pagination"
_PAGE_OF_RE = re.compile(r"(\d+)\s+of\s+(\d+)")
_SWIM_RE = re.compile(r"\bswim", re.IGNORECASE)


def _fit_tags(name: str, page_tags: list[str]) -> list[str]:
    """The page's tags, made to fit one product (see the module text)."""
    if {"Swimwear", "Shorts"} <= set(page_tags):
        wrong = "Shorts" if _SWIM_RE.search(name) else "Swimwear"
        return [t for t in page_tags if t != wrong]
    if set(TAG_VOCABULARY["category"]) & set(page_tags):
        return list(page_tags)
    return TagNormalizer().normalize([*page_tags, *name_types(name)])


class BonobosScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://bonobos.com"

    card_selectors = [CARD]
    name_selectors = [".product-card__title"]
    link_selectors = ['a.product-card__link[href*="/products/"]']
    ready_selector = CARD

    async def scrape(self, page, url: str, tags: list[str], *args, **kwargs):
        products = await super().scrape(page, url, tags, *args, **kwargs)
        for product in products:
            product.tags = _fit_tags(product.item_name, tags)
            product.categories = [{"url": url, "tags": list(product.tags)}]
        return products

    def parse_html(self, soup: BeautifulSoup, tags: list[str]) -> list[Product]:
        # Gift cards are in some category grids and are not clothes.
        cards = [
            c for c in self.find_cards(soup) if "gift-card" not in (self.extract_link(c) or "")
        ]
        products = []
        for card in cards:
            name = self.extract_name(card)
            images = self.extract_images(card)
            # The site has no photo at all for some products; those are not listed.
            if not name or not images:
                continue
            price = self.extract_price(card)
            parsed = parse_price(price)
            colour = card.select_one(".custom-product-subtitle")
            colour_name = (colour.get_text(" ", strip=True) if colour else "") or None
            products.append(
                Product(
                    store=self.store_name,
                    item_name=name,
                    item_image_links=images,
                    item_link=self.extract_link(card),
                    price=price,
                    price_amount=parsed.current,
                    original_price_amount=parsed.original,
                    currency=parsed.currency,
                    tags=tags,
                    color_name=colour_name,
                    item_descriptions=merge_unique_word_lists(
                        unique_words_from_texts([colour_name or ""]),
                        unique_words_from_texts([name]),
                    ),
                )
            )
        return products

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the original price in front of it on a marked-down card."""
        current = card.select_one(".price")
        if current is None:
            return None
        original = card.select_one(".compare-at-price")
        amounts = (e.get_text(strip=True) for e in (original, current) if e is not None)
        return " ".join(a for a in amounts if a) or None

    def extract_link(self, card: Tag) -> str | None:
        link = super().extract_link(card)
        return urlunsplit(urlsplit(link)._replace(query="", fragment="")) if link else None

    def extract_images(self, card: Tag) -> list[str]:
        """The photos of the card. Those not yet loaded hold a `data:` image, which is dropped."""
        gallery = card.select_one(".card-gallery")
        return collect_image_urls(gallery, self.base_url) if gallery else []

    def next_page_url(self, soup: BeautifulSoup, current_url: str) -> str | None:
        control = soup.select_one(PAGE_CONTROL)
        found = _PAGE_OF_RE.search(control.get_text(" ", strip=True)) if control else None
        if not found or int(found[1]) >= int(found[2]):
            return None
        query = f"page={int(found[1]) + 1}"
        return urlunsplit(urlsplit(current_url)._replace(query=query, fragment=""))

    def is_normal_end(self, soup: BeautifulSoup) -> bool:
        """A category with nothing in it now says that it has 0 results."""
        grid = soup.select_one(GRID)
        return grid is not None and grid.get("data-cnstrc-num-results") == "0"
