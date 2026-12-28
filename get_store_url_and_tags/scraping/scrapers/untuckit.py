"""UNTUCKit (untuckit.com) product listing scraper.

A category page draws 70 cards and states how many products it has ("113 Products"). The address
"?page=2" opens the next cards, and on that page the site also loads the cards of the page before
it, so the parser never scrolls or clicks. Paging goes on until the stated number of products is
read. Each card is one product in one of its colours.

Only addresses that start with "womens" say whom a page is for; every other listed page holds
men's clothes, so its products are given the "Mens" tag here. The store sells nothing for children.

Sale pages, the whole-collection pages and the shoes and accessories page name no single clothing
type, so there each product gets the type that its name states.
"""

import re
from urllib.parse import urlsplit, urlunsplit

from bs4 import BeautifulSoup
from bs4.element import Tag

from ...models import Product
from ...tagging import TagNormalizer
from ...tagging.size_ranges import name_types
from ...utils.urls import abs_url
from ..card_descriptions import merge_unique_word_lists, unique_words_from_texts
from ..card_scraper import CardScraper
from ..parsing import parse_price

STORE_NAME = "UNTUCKit"
CARD = "div.boost-pfs-filter-product-item"
TITLE = "a.boost-pfs-filter-product-item-title"
TOTAL = ".boost-pfs-filter-total-product"
MAIN_IMAGE = "img.boost-pfs-filter-product-item-main-image"
PER_PAGE = 70  # cards that one page number adds

# Pages whose products get their type from their name, not from the page.
MIXED_PAGES = frozenset(
    {"sale", "womens-sale", "womens-collection", "shop-all-mens", "shoes-accessories"}
)
# Garment words that the shared name reader does not know, or reads differently.
_NAME_TYPES = (
    (re.compile(r"\bshirt ?dress", re.IGNORECASE), "Dresses"),
    (re.compile(r"\bsneakers?\b", re.IGNORECASE), "Shoes"),
    (re.compile(r"\b(?:socks|belt|card case|fragrance)\b", re.IGNORECASE), "Accessories"),
    (re.compile(r"\bdenim(?: - final sale)?$", re.IGNORECASE), "Jeans"),
    (re.compile(r"\bquarter-zip(?: - final sale)?$", re.IGNORECASE), "Sweaters"),
)
# "name_540x.jpg" is the same photo as "name.jpg", 540 pixels wide.
_IMAGE_WIDTH_RE = re.compile(r"_\d+x(?=\.\w+$)")
_IMAGE_WIDTH = "_900x"


def _slug(url: str) -> str:
    return urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]


def _types(name: str) -> list[str]:
    """The clothing type that a product name states, or none."""
    for pattern, clothing_type in _NAME_TYPES:
        if pattern.search(name):
            return [clothing_type]
    return name_types(name)


def _product_tags(name: str, slug: str, page_tags: list[str]) -> list[str]:
    """The page's tags, made to fit one product (see the module text)."""
    gender = "Womens" if slug.startswith("womens") else "Mens"
    tags = [gender, *page_tags]
    if slug in MIXED_PAGES:
        # The address "shoes-accessories" gives both types to socks and to shoes alike.
        tags = [t for t in tags if t not in ("Shoes", "Accessories")] + _types(name)
    return TagNormalizer().normalize(tags)


def _total(soup: BeautifulSoup) -> int | None:
    """The number of products that the page says the category has."""
    found = soup.select_one(TOTAL)
    digits = re.match(r"\s*([\d,]+)", found.get_text()) if found else None
    return int(digits[1].replace(",", "")) if digits else None


class UntuckitScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.untuckit.com"

    card_selectors = [CARD]
    name_selectors = [TITLE]
    link_selectors = [TITLE]
    ready_selector = CARD

    def __init__(self, store_name: str | None = None):
        super().__init__(store_name)
        self._read: set[str] = set()  # links read so far in the current category

    async def scrape(self, page, url: str, tags: list[str], *args, **kwargs):
        self._read = set()
        products = await super().scrape(page, url, tags, *args, **kwargs)
        slug = _slug(url)
        for product in products:
            product.tags = _product_tags(product.item_name, slug, tags)
            product.categories = [{"url": url, "tags": list(product.tags)}]
        return products

    def parse_html(self, soup: BeautifulSoup, tags: list[str]) -> list[Product]:
        products = []
        for card in self.find_cards(soup):
            name = self.extract_name(card)
            link = self.extract_link(card)
            # Some cards are adverts with no product, and gift cards are not clothes.
            if not name or not link or "gift-card" in link:
                continue
            self._read.add(link)
            price = self.extract_price(card)
            parsed = parse_price(price)
            chosen = card.select_one("button.product-option--selected")
            colour = str(chosen.get("data-option-value") or "") if chosen else ""
            products.append(
                Product(
                    store=self.store_name,
                    item_name=name,
                    item_image_links=self.extract_images(card),
                    item_link=link,
                    price=price,
                    price_amount=parsed.current,
                    original_price_amount=parsed.original,
                    currency=parsed.currency,
                    tags=tags,
                    color_name=colour.replace("-", " ").title() or None,
                    item_descriptions=merge_unique_word_lists(
                        unique_words_from_texts([colour or ""]),
                        unique_words_from_texts([name]),
                    ),
                )
            )
        return products

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the original price in front of it on a marked-down card."""
        regular = card.select_one(".product-price-v2__regular-price .product-price-v2__money")
        sale = card.select_one(".product-price-v2__sale-price .product-price-v2__money")
        amounts = (e.get_text(strip=True) for e in (regular, sale) if e is not None)
        return " ".join(a for a in amounts if a) or None

    def extract_link(self, card: Tag) -> str | None:
        """The plain product address, without the category part, query or "#"."""
        title = card.select_one(TITLE)
        href = title.get("href") if title else None
        if not isinstance(href, str):
            return None
        _, found, handle = urlsplit(href).path.partition("/products/")
        handle = handle.strip("/")
        return f"{self.base_url}/products/{handle}" if found and handle else None

    def extract_images(self, card: Tag) -> list[str]:
        """The front and the second photo. A card that is not yet on screen holds an empty
        `data:` picture in `src` and the photo in `data-src`. The site also writes one file in
        two ways (its own host and Shopify's), so both are written as the store's address."""
        image = card.select_one(MAIN_IMAGE)
        if image is None:
            return []
        front = image.get("data-src") or image.get("src")
        links: list[str] = []
        for src in (front, image.get("data-img-flip-src")):
            if not isinstance(src, str) or src.startswith("data:"):
                continue
            link = self._photo(src)
            if link not in links:
                links.append(link)
        return links

    def _photo(self, src: str) -> str:
        parts = urlsplit(abs_url(src, self.base_url) or "")
        file_name = _IMAGE_WIDTH_RE.sub(_IMAGE_WIDTH, parts.path.rsplit("/", 1)[-1])
        host = urlsplit(self.base_url).netloc
        return urlunsplit(("https", host, f"/cdn/shop/files/{file_name}", parts.query, ""))

    def next_page_url(self, soup: BeautifulSoup, current_url: str) -> str | None:
        """The next page number. The site sometimes loads page 2 into page 1 by itself; asking
        for page 2 then would add nothing and end the category early, so it is skipped."""
        total = _total(soup)
        if total is None or len(self._read) >= total:
            return None
        parts = urlsplit(current_url)
        found = re.search(r"page=(\d+)", parts.query)
        if found:
            number = int(found[1]) + 1
        else:
            number = max(2, len(self.find_cards(soup)) // PER_PAGE + 1)
        return urlunsplit(parts._replace(query=f"page={number}", fragment=""))

    def is_normal_end(self, soup: BeautifulSoup) -> bool:
        """A category with nothing in it says that it has 0 products."""
        return _total(soup) == 0
