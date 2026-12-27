"""J.Crew (jcrew.com) product listing scraper.

A category page holds up to 60 cards; later pages are the same address with `?Npge=N`, read from
the page number buttons. A colour of a style that has its own product code gets its own card, and
one code can appear on several cards (one per shade, or tall and petite), so products are told apart
by that code. The
code is in the link's `colorProductCode` query, which is kept: without it two codes of one style
have the same link.

A card can give a range of prices ("$198-$248"), for the colours or sizes of a product. The
lowest price of the range is saved, both for the current price and for the price before the
discount, so a discount is never shown larger than it is.
"""

import html
import re
import unicodedata
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from bs4.element import Tag

from ...models import Product
from ...utils.urls import abs_url
from ..base import is_complete
from ..card_scraper import CardScraper

STORE_NAME = "JCrew"
CARD = "li.tile[data-cnstrc-item-id]"
PAGE_BUTTONS = 'nav[aria-label="Product Pagination"] [to]'
PAGE_PARAM = "Npge"
LINK_PARAM = "colorProductCode"

# The price before a discount is `wasPrice` or `currentPrice`; `wasPrice` with no sale price
# beside it is simply the price.
LIST_PRICE = '[data-testid="wasPrice"], [data-testid="currentPrice"]'
SALE_PRICE = '[data-testid="nowPrice"], [data-testid="selectColorPrice"]'
_AMOUNT_RE = re.compile(r"\$\d[\d,]*(?:\.\d+)?")

# Folder names that give a page a clothing type it does not hold.
SWEATS_FOLDER = "sweatshirts-and-sweatpants"
INTIMATES_FOLDERS = frozenset({"pajamas-and-intimates", "pajamas-and-underwear"})
UNDERWEAR_PAGES = frozenset({"bras", "underwear"})


def _page_tags(url: str, tags: list[str]) -> list[str]:
    """The page's tags without the type that only its folder's name gave it."""
    folders = urlsplit(url).path.rstrip("/").split("/")
    page = folders[-1]
    unwanted = set()
    if SWEATS_FOLDER in folders[:-1]:
        unwanted = {"Sweaters"} if "sweatpants" in page else {"Bottoms"}
    elif INTIMATES_FOLDERS.intersection(folders[:-1]) and page not in UNDERWEAR_PAGES:
        unwanted = {"Underwear"}
    return [t for t in tags if t not in unwanted]


def _letters(text: str) -> str:
    """Only the letters and digits, so a name and its address form ("j-crew") compare equal."""
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", text).lower())


def _without_name(path: str, name: str) -> str:
    """The product path without the segment that spells the product's name, if it has one."""
    parts = path.rstrip("/").split("/")
    if len(parts) > 2 and _letters(parts[-2]) == _letters(name):
        del parts[-2]
    return "/".join(parts)


def _lowest(card: Tag, selector: str) -> str | None:
    """The first amount in the element's text: the price, or the low end of a range."""
    element = card.select_one(selector)
    found = _AMOUNT_RE.search(element.get_text(" ", strip=True)) if element else None
    return found.group() if found else None


class JCrewScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.jcrew.com"

    card_selectors = [CARD]
    link_selectors = ['a[href*="colorProductCode="]']
    ready_selector = CARD
    image_attrs = ("src",)  # srcset repeats the same photo at many widths
    # Product photos only; the colour swatches end in `_sw`.
    image_keep = staticmethod(lambda url: not urlsplit(url).path.endswith("_sw"))  # type: ignore[assignment]

    async def scrape(self, page, url: str, tags: list[str], *args, **kwargs):
        return await super().scrape(page, url, _page_tags(url, tags), *args, **kwargs)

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
        """The card's name attribute, which holds HTML codes such as "&trade;"."""
        name = card.get("data-cnstrc-item-name")
        return (html.unescape(name).strip() or None) if isinstance(name, str) else None

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the price before the discount in front of it when there is one."""
        before = _lowest(card, LIST_PRICE)
        sale = _lowest(card, SALE_PRICE)
        return " ".join(p for p in (before, sale) if p) or None

    def extract_link(self, card: Tag) -> str | None:
        """The product address with only the product code of its query and no name in its path.

        Some listings link a product with its name in the path and others without, and tall or
        petite listings differ only in that name. The shorter address opens the same product, so
        it gives each product code one link.
        """
        link = super().extract_link(card)
        if not link:
            return None
        parts = urlsplit(link)
        code = parse_qs(parts.query).get(LINK_PARAM)
        if not code:
            return None
        # The attribute still holds codes such as "&trade;", which the address spells out.
        path = _without_name(parts.path, str(card.get("data-cnstrc-item-name") or ""))
        query = urlencode({LINK_PARAM: code[0]})
        return urlunsplit(parts._replace(path=path, query=query, fragment=""))

    def style_group_id(self, product: Product) -> str | None:
        """The style code that ends the product's path, shared by all its product codes."""
        style = urlsplit(product.item_link or "").path.rstrip("/").rsplit("/", 1)[-1]
        return f"{product.store}:{style}" if style else super().style_group_id(product)

    def next_page_url(self, soup: BeautifulSoup, current_url: str) -> str | None:
        """The page button for the page after this one, or None on the last page."""
        current = parse_qs(urlsplit(current_url).query).get(PAGE_PARAM, ["1"])[0]
        if not current.isdigit():
            return None
        wanted = {PAGE_PARAM: [str(int(current) + 1)]}
        for button in soup.select(PAGE_BUTTONS):
            href = str(button["to"])
            # The "view 120" button asks for another page size, so the query must match exactly.
            if parse_qs(urlsplit(href).query) == wanted:
                return abs_url(href, self.base_url)
        return None
