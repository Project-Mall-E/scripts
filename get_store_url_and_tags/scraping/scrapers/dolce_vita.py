"""Dolce Vita (dolcevita.com) shoe listing scraper.

The grid is drawn by the Fast Simon search app: about 57 cards, then more as the shopper scrolls.
The address "?page=N" shows the first N of those steps together, and robots.txt allows it, so the
parser opens that address and never scrolls. The count above the grid says when to stop.

A card is one style in one colour. Every card holds a "compare" price element, hidden on a card
that is not marked down and then sometimes lower than the price, so the original price is read
only from a card marked as having one. A third price, "with code EXTRA", is not read.

The store sells women's shoes and its addresses name no gender, so the parser adds the "Womens"
and "Shoes" tags to every page it reads.
"""

import re
from urllib.parse import parse_qs, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from bs4.element import Tag

from ...utils.urls import abs_url
from ..card_scraper import CardScraper

STORE_NAME = "DolceVita"
CARD = "div.fs-results-product-card"
LINK = "a.fs-product-image-link"
RESULT_COUNT = ".fs-num-results"
STORE_TAGS = ("Womens", "Shoes")
# The image server is asked for this width instead of the 417 pixels of the grid.
_WIDTH_RE = re.compile(r"\?width=417&")


def _page(url: str) -> int:
    value = parse_qs(urlsplit(url).query).get("page", ["1"])[0]
    return int(value) if value.isdigit() else 1


class DolceVitaScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.dolcevita.com"
    shopify_size_feed = True

    card_selectors = [CARD]
    link_selectors = [LINK]
    ready_selector = CARD

    async def scrape(self, page, url: str, tags: list[str], *args, **kwargs):
        tags = [*tags, *(t for t in STORE_TAGS if t not in tags)]
        return await super().scrape(page, url, tags, *args, **kwargs)

    def extract_name(self, card: Tag) -> str | None:
        """The name with each word starting in a capital, as the site shows it."""
        title = card.select_one(".fs-product-title")
        words = title.get_text(" ", strip=True).split() if title else []
        return " ".join(w[0].upper() + w[1:] for w in words) or None

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the original price in front of it on a marked-down card."""
        current = self._amount(card, ".fs-price")
        if not current:
            return None
        marked_down = card.select_one(".price-container.price-is-compare") is not None
        original = self._amount(card, ".fs-compare") if marked_down else ""
        return " ".join(p for p in (original, current) if p)

    @staticmethod
    def _amount(card: Tag, selector: str) -> str:
        """The price in the element, as "$129.90", without the words for screen readers."""
        element = card.select_one(selector)
        if element is None:
            return ""
        texts = (
            str(text).strip()
            for text in element.find_all(string=True)
            if text.find_parent(class_="sr-only") is None
        )
        return "".join(texts)

    def extract_link(self, card: Tag) -> str | None:
        """The product's own page, without the "/collections/..." part of the card's link."""
        link = card.select_one(LINK)
        url = abs_url(str(link.get("href") or ""), self.base_url) if link else None
        if not url:
            return None
        parts = urlsplit(url)
        _, found, handle = parts.path.partition("/products/")
        if not found or not handle:
            return None
        return urlunsplit(parts._replace(path=f"/products/{handle}", query="", fragment=""))

    def extract_images(self, card: Tag) -> list[str]:
        photos = (
            str(img.get("src") or "") for img in card.select(".fs-product-main-image-wrapper img")
        )
        return list(
            dict.fromkeys(
                _WIDTH_RE.sub("?width=1080&", p) for p in photos if p.startswith("https://")
            )
        )

    def next_page_url(self, soup: BeautifulSoup, current_url: str) -> str | None:
        """The same category one step further, while the page holds fewer cards than it counts."""
        count = soup.select_one(RESULT_COUNT)
        total = re.search(r"\d[\d,]*", count.get_text()) if count else None
        shown = len(soup.select(CARD))
        if not total or not shown or shown >= int(total.group().replace(",", "")):
            return None
        query = f"page={_page(current_url) + 1}"
        return urlunsplit(urlsplit(current_url)._replace(query=query, fragment=""))
