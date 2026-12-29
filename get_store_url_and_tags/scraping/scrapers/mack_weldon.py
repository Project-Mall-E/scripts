"""Mack Weldon (mackweldon.com) product listing scraper.

A category page draws up to 48 cards; the next page is "?page=N". Each card is drawn in the
browser. The server's own copy of the card stays in the page, hidden, and its price can differ
from the one the shopper sees, so it is read only when the card was not drawn. Unfilled
templates stay in the page too and are not read.

The site sells its own brand, for men, so a product is given the "Mens" tag unless its name
says it is for women or children. The pages mix goods and some name no type (sale pages), so
each product gets the type that its name states, and its page's type only when the name states
none.
"""

import re
from urllib.parse import parse_qs, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from bs4.element import Tag

from ...models import Product
from ...tagging import TagNormalizer
from ...tagging.size_ranges import name_types
from ...tagging.vocabulary import TAG_VOCABULARY
from ...utils.urls import abs_url
from ..card_descriptions import merge_unique_word_lists, unique_words_from_texts
from ..card_scraper import CardScraper
from ..parsing import parse_price

STORE_NAME = "MackWeldon"
CARD = "div.product-card"
# The server's copy of the card, shown only until the browser has drawn the card.
FALLBACK = '[x-show="!product"]'
# The packshot and the first photo of a model wearing it. Color swatches are other images.
PHOTOS = ("img.product-card__productImage", "img.product-card__desktopGalleryImage")
# Not products: a gift card, and the pages that build a pack of several shirts.
_NOT_PRODUCTS = re.compile(r"^gift-card$|-bundle-product$")

# Words that the shared name reader reads wrongly ("Dress Sock", "Jersey Trunk") or not at all.
# The first pattern that matches wins.
_STYLE_TYPES = tuple(
    (re.compile(pattern, re.IGNORECASE), types)
    for pattern, types in (
        (
            r"\b(?:socks?|belts?|hat|beanie|gloves?|scarf|backpack|duffle|tote|weekender|"
            r"briefcase|travel kit|wallet|card case|mug|bottle holder|shave set)\b",
            ["Accessories"],
        ),
        (r"\bslippers?\b", ["Shoes"]),
        (r"\bswim\b.*\bshorts?\b", ["Shorts", "Swimwear"]),
        (r"\bswim\b", ["Swimwear"]),
        (r"\b(?:sets?|essentials pack)\b", ["Sets"]),
        (r"\bundershirts?\b", ["Tops", "Underwear"]),
        (r"\b(?:boxers?|briefs?|trunks?|long underwear|performance tight)\b", ["Underwear"]),
        # Not the "short" of "Short Sleeve".
        (r"\b(?:sweat)?shorts?\b(?![- ]sleeve)", ["Shorts"]),
        (r"\b(?:chino|sweatpants?)\b", ["Bottoms"]),
        (r"\b(?:bomber|chore jacket)\b", ["Outerwear"]),
        (r"(?:\b(?:quarter|full)[- ]zip|\bpopover|\bfleece)$", ["Sweaters"]),
        (r"\b(?:button up|overshirt|oxford|long sleeve crew)$", ["Tops"]),
    )
)
_WOMEN = re.compile(r"\bwom[ae]n(?:['’]?s)?\b", re.IGNORECASE)
_CHILD = re.compile(r"\b(?:kids?|boys?|girls?|toddlers?|youth)\b", re.IGNORECASE)
_GENDERS = frozenset(TAG_VOCABULARY["gender"])
# The page tags that name a kind of goods. "Activewear" says what a thing is for, so it stays.
_PAGE_TYPE_TAGS = frozenset(TAG_VOCABULARY["category"]) - {"Activewear"}


def _types(name: str) -> list[str]:
    """The clothing types that a product name states, or none."""
    for pattern, types in _STYLE_TYPES:
        if pattern.search(name):
            return types
    return name_types(name)


def _product_tags(name: str, page_tags: list[str], marked_down: bool) -> list[str]:
    """The page's tags, made to fit one product (see the module text)."""
    if _WOMEN.search(name) or "Womens" in page_tags:
        gender = "Womens"
    elif _CHILD.search(name) or "Kids" in page_tags:
        gender = "Kids"
    else:
        gender = "Mens"
    # A sale page also holds goods at full price.
    tags = [t for t in page_tags if t not in _GENDERS and (t != "Sale" or marked_down)]
    types = _types(name)
    if types:
        tags = [t for t in tags if t not in _PAGE_TYPE_TAGS] + types
    return TagNormalizer().normalize([gender, *tags])


class MackWeldonScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://mackweldon.com"

    card_selectors = [CARD]
    name_selectors = ["h3.product-card__title"]
    link_selectors = ['a[href*="/products/"]']
    ready_selector = "div.product-card.--hydrated h3.product-card__title"

    async def scrape(self, page, url: str, tags: list[str], *args, **kwargs):
        products = await super().scrape(page, url, tags, *args, **kwargs)
        for product in products:
            marked_down = product.original_price_amount is not None
            product.tags = _product_tags(product.item_name, tags, marked_down)
            product.categories = [{"url": url, "tags": list(product.tags)}]
        return products

    def parse_html(self, soup: BeautifulSoup, tags: list[str]) -> list[Product]:
        products = []
        for card in self.find_cards(soup):
            name = self.extract_name(card)
            link = self.extract_link(card)
            if not name or not link or _NOT_PRODUCTS.search(link.rsplit("/", 1)[-1]):
                continue
            price = self.extract_price(card)
            parsed = parse_price(price)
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
                    item_descriptions=merge_unique_word_lists(unique_words_from_texts([name])),
                )
            )
        return products

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the original price in front of it on a marked-down card."""
        boxes = card.select(".product-card__priceBox")
        drawn = [b for b in boxes if not _in_fallback(b, card)]
        for box in [*drawn, *boxes]:
            current = _first_text(box, "span.product-card__priceBox__price")
            if current:
                was = _first_text(box, "s.product-card__priceBox__price")
                return f"{was} {current}" if was else current
        return None

    def extract_link(self, card: Tag) -> str | None:
        """The plain product address, without the color of the card."""
        link = super().extract_link(card)
        return urlunsplit(urlsplit(link)._replace(query="", fragment="")) if link else None

    def extract_images(self, card: Tag) -> list[str]:
        links: list[str] = []
        for selector in PHOTOS:
            for image in card.select(selector):
                src = image.get("src")
                if image.find_parent("template") or not isinstance(src, str):
                    continue
                link = abs_url(src, self.base_url)
                if link and not src.startswith("data:"):
                    links.append(link)
                    break
        return links

    def next_page_url(self, soup: BeautifulSoup, current_url: str) -> str | None:
        """The link to the page number after this one; the last page has none."""
        number = int(parse_qs(urlsplit(current_url).query).get("page", ["1"])[0])
        for link in soup.select('a.js-page-link[href*="page="]'):
            target = abs_url(str(link["href"]), self.base_url)
            if target and parse_qs(urlsplit(target).query).get("page") == [str(number + 1)]:
                return target
        return None


def _in_fallback(element: Tag, card: Tag) -> bool:
    fallbacks = card.select(FALLBACK)
    return any(parent in fallbacks for parent in element.parents)


def _first_text(box: Tag, selector: str) -> str | None:
    """The text of the first filled element. A template's elements are empty."""
    for element in box.select(selector):
        text = element.get_text(strip=True)
        if text and not element.find_parent("template"):
            return text
    return None
