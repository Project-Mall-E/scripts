"""Chubbies (chubbiesshorts.com) product listing scraper.

A category page draws 20 cards and holds a hidden "Load more products" link to "?page=N", so the
parser follows that link and never clicks. The link is missing on the last page. The same grid
class is used by a carousel of other products, so only grid cards are read.

The site sells its own brand, for men and for children. No address says "mens", so a product is
given the "Mens" tag here unless its page or its name shows that it is for children.

The category pages mix goods ("Casual Shorts & Pants" holds both), so each product gets the type
that its style name states, and its page's type only when the name states none.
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

STORE_NAME = "Chubbies"
CARD = 'div[data-cnstrc-item-id][class*="_gridCell"]'
NEXT_LINK = 'a[class*="_crawlerLink"][href]'
PHOTO_WIDTH = "900"

# Style words that the shared name reader does not know.
_STYLE_TYPES = (
    (re.compile(r"\b(?:trunks?|briefs?|rash ?guard)\b", re.IGNORECASE), "Swimwear"),
    (re.compile(r"\b(?:chubbsie|rompers?)\b", re.IGNORECASE), "Dresses"),
    (re.compile(r"\b(?:robe|pajama shirt)\b", re.IGNORECASE), "Sleepwear"),
    (
        re.compile(r"\b(?:hats?|beanie|headband|bottle|cup|decal|socks?)\b", re.IGNORECASE),
        "Accessories",
    ),
    # Not the "short" of "Short Sleeve".
    (re.compile(r"\bshorts?\b(?![- ]sleeve)", re.IGNORECASE), "Shorts"),
    (re.compile(r"\b(?:hoodies?\b|quarter[- ]zip\b|crew ?neck$)", re.IGNORECASE), "Sweaters"),
    (re.compile(r"\bchino\b", re.IGNORECASE), "Bottoms"),
    (re.compile(r"\b(?:overshirt|flannel|rugby)\b$", re.IGNORECASE), "Tops"),
)
# Children's words in a product address or style name. "lil" is the store's word for a toddler's
# size.
_CHILD = re.compile(r"(?:^|[- ])(?:kids?|boys?|toddlers?|youth|lil)(?:[- ]|$)", re.IGNORECASE)
# The page tags that name a kind of goods. "Activewear" says what a thing is for, so it stays.
_PAGE_TYPE_TAGS = frozenset(TAG_VOCABULARY["category"]) - {"Activewear"}


def _slug(url: str) -> str:
    return urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]


def _types(style: str) -> list[str]:
    """The clothing type that a style name states, or none."""
    for pattern, clothing_type in _STYLE_TYPES:
        if pattern.search(style):
            swim = clothing_type == "Shorts" and "swim" in style.lower()
            return [clothing_type, "Swimwear"] if swim else [clothing_type]
    return name_types(style)


def _product_tags(style: str, handle: str, page_tags: list[str]) -> list[str]:
    """The page's tags, made to fit one product (see the module text)."""
    tags = list(page_tags)
    if "Kids" not in tags and (_CHILD.search(handle) or _CHILD.search(style)):
        tags.append("Kids")
    if "Kids" in tags:
        tags = [t for t in tags if t != "Mens"]
    else:
        tags.insert(0, "Mens")
    types = _types(style)
    if types:
        tags = [t for t in tags if t not in _PAGE_TYPE_TAGS] + types
    return TagNormalizer().normalize(tags)


class ChubbiesScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.chubbiesshorts.com"

    card_selectors = [CARD]
    link_selectors = ['a[href*="/products/"]']
    price_selectors = ['[class*="_productCardPrice"]']
    ready_selector = CARD

    async def scrape(self, page, url: str, tags: list[str], *args, **kwargs):
        products = await super().scrape(page, url, tags, *args, **kwargs)
        for product in products:
            style = product.item_name.split(" - ", 1)[0]
            handle = _slug(product.item_link or "")
            product.tags = _product_tags(style, handle, tags)
            product.categories = [{"url": url, "tags": list(product.tags)}]
        return products

    def parse_html(self, soup: BeautifulSoup, tags: list[str]) -> list[Product]:
        products = []
        for card in self.find_cards(soup):
            name = self.extract_name(card)
            link = self.extract_link(card)
            if not name or not link or "gift-card" in link:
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

    def extract_name(self, card: Tag) -> str | None:
        """Style and print ("Originals Stretch Short - The Cobblestones"): many products have
        the same style name."""
        parts = (card.select_one("h3"), card.select_one('p[class*="_title"]'))
        words = [" ".join(p.get_text().split()) for p in parts if p is not None]
        return " - ".join(w for w in words if w) or None

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the original price in front of it on a marked-down card."""
        box = card.select_one('[class*="_productCardPrice"]')
        if box is None:
            return None
        amounts = (box.select_one('[class*="_compareAtPrice"]'), box.select_one(".mainPrice"))
        return " ".join(a.get_text(strip=True) for a in amounts if a is not None) or None

    def extract_link(self, card: Tag) -> str | None:
        """The plain product address, without a query or "#"."""
        link = super().extract_link(card)
        return urlunsplit(urlsplit(link)._replace(query="", fragment="")) if link else None

    def extract_images(self, card: Tag) -> list[str]:
        """The two photos of the card. A card that plays a video has its still picture in
        `poster`."""
        links: list[str] = []
        for media in card.select('a[href*="/products/"] > :is(img, video)'):
            src = media.get("poster") if media.name == "video" else media.get("src")
            if not isinstance(src, str) or src.startswith("data:"):
                continue
            link = self._photo(src)
            if link not in links:
                links.append(link)
        return links

    def _photo(self, src: str) -> str:
        """The photo at a width that suits a phone screen (the card asks for a thumbnail)."""
        parts = urlsplit(abs_url(src, self.base_url) or "")
        keep = [p for p in parts.query.split("&") if p.startswith("v=")]
        return urlunsplit(parts._replace(query="&".join([*keep, f"width={PHOTO_WIDTH}"])))

    def next_page_url(self, soup: BeautifulSoup, current_url: str) -> str | None:
        """The link to the page number after this one. A later page also links back."""
        number = int(parse_qs(urlsplit(current_url).query).get("page", ["1"])[0])
        for link in soup.select(NEXT_LINK):
            target = abs_url(str(link["href"]), self.base_url)
            if target and parse_qs(urlsplit(target).query).get("page") == [str(number + 1)]:
                return target
        return None
