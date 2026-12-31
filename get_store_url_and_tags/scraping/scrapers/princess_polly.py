"""Princess Polly (Shopify) product listing scraper.

The category page's JSON-LD lists names and links but no prices, so the product tiles are read
instead. Tiles the page has not filled in yet (grey placeholders with no name) are skipped.
Later pages come from the numbered pagination links (`?page=N`).
"""

from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from bs4.element import Tag

from ..card_scraper import CardScraper

STORE_NAME = "PrincessPolly"


class PrincessPollyScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://us.princesspolly.com"
    # No size feed: robots.txt disallows "?limit", and 30 products a page is over the daily budget.

    card_selectors = ["div.product-tile"]
    name_selectors = ["a.product-tile__name"]
    price_selectors = ["span.product-tile__price[data-product-price]"]
    link_selectors = ["a.product-tile__name"]
    # `srcset` lists the same photo ten times at other sizes; `src` is one URL per photo.
    image_attrs = ("src",)

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the struck-through price in front of it when there is one."""
        current = super().extract_price(card)
        struck = card.select_one("s[data-product-price-sale]")
        was = struck.get_text(strip=True) if struck else ""
        return f"{was} {current}" if was and current else current

    def next_page_url(self, soup: BeautifulSoup, current_url: str) -> str | None:
        """The pagination link for the page after this one, or None on the last page."""
        current = parse_qs(urlsplit(current_url).query).get("page", ["1"])[0]
        if not current.isdigit():
            return None
        wanted = f"page={int(current) + 1}"
        for link in soup.select("a.paginate__link[href]"):
            href = str(link["href"])
            if urlsplit(href).query == wanted:
                return href
        return None
