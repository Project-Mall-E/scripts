"""Saucony (saucony.com) shoe listing scraper.

A category page shows up to 48 cards. Its "Load More" button holds the address of the next
cards (`?start=48&sz=48&format=load-more`), which robots.txt allows. An email sign-up box covers
the button, so the parser opens that address and never clicks. The answer holds only the next
cards and, when there are more, the next button.

A card is one style in one colour. It also shows swatches of the other colours, which are not
read, and it can start with a badge picture ("Best Sellers"), which is not a photo of the shoe.

Every listed page is a shoe page, but an address does not have to say so. The parser adds the
"Shoes" tag to every page it reads.
"""

from urllib.parse import parse_qs, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from bs4.element import Tag

from ...utils.urls import abs_url
from ..card_scraper import CardScraper

STORE_NAME = "Saucony"
# Some pages also show recommended products in carousels; only the cards of the grid are read.
CARD = "ul#search-result-items div.product-tile[data-itemid]"
NAME_LINK = "a.name-link"
NEXT_PAGE = "a.load-more-cta[data-grid-url]"
# The photo shown, then the one shown when the pointer is over it.
PHOTO_ATTRS = ("data-main-image-url", "data-alt-image-url")
_PAGE_QUERY = frozenset({"start", "sz", "format"})


def _start(url: str) -> int:
    value = parse_qs(urlsplit(url).query).get("start", ["0"])[0]
    return int(value) if value.isdigit() else 0


class SauconyScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.saucony.com"

    card_selectors = [CARD]
    name_selectors = [NAME_LINK]
    ready_selector = CARD

    async def scrape(self, page, url: str, tags: list[str], *args, **kwargs):
        if "Shoes" not in tags:
            tags = [*tags, "Shoes"]
        return await super().scrape(page, url, tags, *args, **kwargs)

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the regular price in front of it on a marked-down card."""
        current = self._amount(card, ".product-pricing .product-sales-price")
        if not current:
            return None
        original = self._amount(card, ".product-pricing .product-standard-price")
        return " ".join(p for p in (original, current) if p)

    @staticmethod
    def _amount(card: Tag, selector: str) -> str:
        """The price in the element, without the words for screen readers ("Sale Price")."""
        element = card.select_one(selector)
        if element is None:
            return ""
        texts = (
            str(text).strip()
            for text in element.find_all(string=True)
            if text.find_parent(class_="visually-hidden") is None
        )
        return " ".join(t for t in texts if t)

    def extract_link(self, card: Tag) -> str | None:
        """The product's page, without the colour query of the link."""
        link = card.select_one(NAME_LINK)
        url = abs_url(str(link.get("href") or ""), self.base_url) if link else None
        return urlunsplit(urlsplit(url)._replace(query="", fragment="")) if url else None

    def extract_images(self, card: Tag) -> list[str]:
        photo = card.select_one(".main-image img")
        if photo is None:
            return []
        urls = (str(photo.get(attr) or "") for attr in PHOTO_ATTRS)
        return list(dict.fromkeys(u for u in urls if u.startswith("https://")))

    def next_page_url(self, soup: BeautifulSoup, current_url: str) -> str | None:
        """The address the "Load More" button holds, when it is later in this same category."""
        button = soup.select_one(NEXT_PAGE)
        url = abs_url(str(button.get("data-grid-url") or ""), current_url) if button else None
        if not url:
            return None
        here, there = urlsplit(current_url), urlsplit(url)
        same_category = (there.scheme, there.netloc, there.path) == (
            here.scheme,
            here.netloc,
            here.path,
        )
        if not same_category or set(parse_qs(there.query)) - _PAGE_QUERY:
            return None
        return url if _start(url) > _start(current_url) else None
