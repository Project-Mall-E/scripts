"""Edikted (Shopify) product listing scraper.

Only the collection's own grid is read: the cart drawer holds recommended product cards too.
A card shows the current price and, when marked down, a struck-through "Comp. value".
Later pages come from the numbered pagination links (`?page=N`).
"""

import re
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from bs4.element import Tag

from ...utils.urls import abs_url
from ..card_scraper import CardScraper

STORE_NAME = "Edikted"

# A product opened from a collection has the collection in its path.
_COLLECTION_PREFIX_RE = re.compile(r"/collections/[^/]+(?=/products/)")
_AMOUNT_RE = re.compile(r"\$\s?\d[\d.,]*")


class EdiktedScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://edikted.com"
    shopify_size_feed = True

    card_selectors = [".collection__products-list product-card.product-card"]
    name_selectors = [".product-card__title"]
    price_selectors = [".product-card__price"]
    link_selectors = ["a.product-card__image"]
    ready_selector = ".collection__products-list .product-card__title"

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the struck-through price in front of it when there is one."""
        price = card.select_one(".product-card__price")
        if price is None:
            return None
        current = price.select_one(".price-highlight")
        if current is None:
            return price.get_text(" ", strip=True) or None
        amounts = [current.get_text(strip=True)]
        struck = price.select_one("s")
        was = _AMOUNT_RE.search(struck.get_text(" ", strip=True)) if struck else None
        if was:
            amounts.insert(0, was.group())
        return " ".join(a for a in amounts if a) or None

    def extract_link(self, card: Tag) -> str | None:
        """The product's own URL, so one product found in two collections is saved once."""
        link = super().extract_link(card)
        return abs_url(_COLLECTION_PREFIX_RE.sub("", link), self.base_url) if link else None

    def extract_images(self, card: Tag) -> list[str]:
        """Photos only: the card also holds badge artwork."""
        photos = card.select_one("a.product-card__image")
        return super().extract_images(photos) if photos else []

    def next_page_url(self, soup: BeautifulSoup, current_url: str) -> str | None:
        """The pagination link for the page after this one, or None on the last page."""
        current = parse_qs(urlsplit(current_url).query).get("page", ["1"])[0]
        if not current.isdigit():
            return None
        wanted = f"page={int(current) + 1}"
        for link in soup.select(".pagination__list-item a[href]"):
            href = str(link["href"])
            if urlsplit(href).query == wanted:
                return abs_url(href, self.base_url)
        return None
