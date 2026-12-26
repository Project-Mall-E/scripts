"""Express product listing scraper.

Most class names on the site are generated, so the cards are found by their data attributes.
A card shows the original price and, after it, the current one. Every color of a product has
its own link (`/pro/<id>/color/<color>`, sometimes with a space in it): the color part is
dropped, so a product shown in two colors is one product.
Later pages are `<category URL>/page/<N>`, read from the page number links.
"""

import copy
import re
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from bs4.element import Tag

from ...models import Product
from ...utils.urls import abs_url
from ..base import is_complete
from ..card_scraper import CardScraper

STORE_NAME = "Express"

_COLOR_RE = re.compile(r"/color/[^?#]*")
_PAGE_RE = re.compile(r"/page/(\d+)$")


class ExpressScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.express.com"

    card_selectors = ["div[data-product-sku]"]
    name_selectors = ["a[data-product-id]"]
    price_selectors = [".price__price"]
    link_selectors = ["a[data-product-id]"]
    ready_selector = "div[data-product-sku] .price__price"
    # Product photos only; color swatches are the same path with `_s?`.
    image_keep = staticmethod(lambda url: "/expressfashion/" in url and "_s?" not in url)  # type: ignore[assignment]

    def parse_html(self, soup: BeautifulSoup, tags: list[str]) -> list[Product]:
        products: list[Product] = []
        links: set[str] = set()
        for product in super().parse_html(soup, tags):
            if product.item_link in links:
                continue
            # A card that is dropped later must not hide a whole card of the same product.
            if product.item_link and is_complete(product) is None:
                links.add(product.item_link)
            products.append(product)
        return products

    def extract_name(self, card: Tag) -> str | None:
        """The link text, without the text that only screen readers get."""
        link = card.select_one("a[data-product-id]")
        if link is None:
            return None
        link = copy.copy(link)
        for hidden in link.select(".srOnly"):
            hidden.decompose()
        return link.get_text(" ", strip=True) or None

    def extract_price(self, card: Tag) -> str | None:
        price = card.select_one(".price__price")
        return (price.get_text(" ", strip=True) or None) if price else None

    def extract_link(self, card: Tag) -> str | None:
        link = super().extract_link(card)
        return abs_url(_COLOR_RE.sub("", link), self.base_url) if link else None

    def extract_descriptions(self, card: Tag, name: str) -> list[str]:
        """The color swatches are labelled with image numbers, which describe nothing."""
        return [w for w in super().extract_descriptions(card, name) if not w.isdigit()]

    def next_page_url(self, soup: BeautifulSoup, current_url: str) -> str | None:
        """The page number link for the page after this one, or None on the last page."""
        path = urlsplit(current_url).path.rstrip("/")
        page = _PAGE_RE.search(path)
        number = int(page.group(1)) if page else 1
        wanted = f"{_PAGE_RE.sub('', path)}/page/{number + 1}"
        for link in soup.select("a[href]"):
            href = str(link["href"])
            if urlsplit(href).path == wanted:
                return abs_url(href, self.base_url)
        return None
