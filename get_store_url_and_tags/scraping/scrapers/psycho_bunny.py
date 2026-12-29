"""Psycho Bunny (psychobunny.com) product listing scraper.

A category page draws the store's own grid (`#product-grid`, 16 products, the next page is
"?page=N") and also a second grid from a recommendation service, which replaces it on screen.
Menus hold product cards too. Only the store's own grid is read: it is in the server's page and
lists the whole category.

Each card carries the store's product tags, and they say whom a product is for
("department:Mens") and what it is ("category:Polos"). They are read before the page's address,
because a category page mixes kinds of goods and the sale page mixes everything. Each color is
a product of its own, with its own address.
"""

import re
from urllib.parse import parse_qs, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from bs4.element import Tag

from ...models import Product
from ...tagging import TagNormalizer
from ...tagging.size_ranges import name_types
from ...tagging.sizes import merge_sizes
from ...tagging.vocabulary import TAG_VOCABULARY
from ...utils.urls import abs_url
from ..card_descriptions import merge_unique_word_lists, unique_words_from_texts
from ..card_scraper import CardScraper
from ..parsing import parse_price

STORE_NAME = "PsychoBunny"
# A card of the store's own grid. A promotion tile in the grid has no product id.
CARD = "#product-grid > li > [data-product-id]"
PRICE = '[sub-section-id="product-card-price"]'
PHOTOS = '[sub-section-id="product-card-main-image"] img'
SIZE_BUTTONS = '[sub-section-id="product-card-size-variants"] button.single-variant-button'
PHOTO_WIDTH = 1080

# The store's "category:" tags, in lower case, and the clothing types they stand for.
_CATEGORY_TYPES = {
    "accessories": ["Accessories"],
    "bags and wallets": ["Bags", "Accessories"],
    "belts": ["Accessories"],
    "bracelets": ["Accessories"],
    "necklaces-bracelets": ["Accessories"],
    "dresses": ["Dresses"],
    "outerwear": ["Outerwear"],
    "pants": ["Bottoms"],
    "sweatpants": ["Bottoms"],
    "polos": ["Tops"],
    "shirts": ["Tops"],
    "tees": ["T-Shirts"],
    "t-shirts": ["T-Shirts"],
    "shorts": ["Shorts"],
    "skirts": ["Skirts"],
    "slippers": ["Shoes"],
    "sweaters": ["Sweaters"],
    "sweaters & cardigans": ["Sweaters"],
    "sweatshirts and hoodies": ["Sweaters"],
    "swimwear": ["Swimwear"],
}
# Goods whose category tags are too wide ("Footwear" on socks, "Lounge and Underwear" on
# slippers), so the name decides. The first pattern that matches wins.
_NAME_TYPES = tuple(
    (re.compile(pattern, re.IGNORECASE), types)
    for pattern, types in (
        (r"\bsocks?\b", ["Accessories"]),
        (r"\b(?:slides?|slippers?)\b", ["Shoes"]),
        (r"\b(?:boxers?|briefs?)\b", ["Underwear"]),
        (r"\btank tops?\b", ["Tops"]),
    )
)
_GENDERS = ("Mens", "Womens", "Kids")
# What a name says when a card has no department tag.
_NAME_GENDERS = (
    ("Womens", re.compile(r"\bwom[ae]n(?:['’]?s)?\b", re.IGNORECASE)),
    ("Kids", re.compile(r"\b(?:kids?|boys?|girls?|toddlers?)\b", re.IGNORECASE)),
    ("Mens", re.compile(r"\bm[ae]n(?:['’]?s)?\b", re.IGNORECASE)),
)
# The page tags that name a kind of goods.
_PAGE_TYPE_TAGS = frozenset(TAG_VOCABULARY["category"]) - {"Activewear"}
# "2/XXS" and "2 - XXS" are the store's own size number with the letter size; "XS/5-6" and
# "XXS/4" are a child's letter size with the ages. The letter is kept.
_NUMBERED_SIZE = re.compile(r"^\d+(?:/| - )(?=[A-Z])")
_AGED_SIZE = re.compile(r"^([A-Z]+)/\d+(?:-\d+)?$")
# Not goods to wear or carry.
_NOT_PRODUCTS = re.compile(r"\bgift (?:card|box)\b", re.IGNORECASE)
# A photo served through the image proxy is the store's own file behind the proxy's prefix.
_PROXY = re.compile(r"^https://scdn\.speedsize\.com/[^/]+/(?=www\.psychobunny\.com/)")


def _card_tags(card: Tag, key: str) -> list[str]:
    """The values of the card's "key:value" product tags."""
    prefix = f"{key}:"
    found = str(card.get("data-product-tags") or "").split(",")
    return [t[len(prefix) :].strip() for t in found if t.startswith(prefix)]


def _types(name: str, categories: list[str]) -> list[str]:
    """The clothing types of a product, from its name or its category tags, or none."""
    for pattern, types in _NAME_TYPES:
        if pattern.search(name):
            return types
    found = [t for c in categories for t in _CATEGORY_TYPES.get(c.lower(), [])]
    return list(dict.fromkeys(found)) or name_types(name)


def _genders(name: str, departments: list[str], page_tags: list[str]) -> list[str]:
    """Whom the product is for: the card's departments, else the name, else the page, else men."""
    found = [g for g in _GENDERS if g in departments]
    found = found or [g for g, pattern in _NAME_GENDERS if pattern.search(name)][:1]
    return found or [g for g in _GENDERS if g in page_tags] or ["Mens"]


def _product_tags(
    product: Product, departments: list[str], categories: list[str], page_tags: list[str]
) -> list[str]:
    """The page's tags, made to fit one product (see the module text)."""
    marked_down = product.original_price_amount is not None
    # A sale page's "Sale" holds only for a product whose card shows the old price.
    tags = [t for t in page_tags if t not in _GENDERS and (t != "Sale" or marked_down)]
    types = _types(product.item_name, categories)
    if types:
        tags = [t for t in tags if t not in _PAGE_TYPE_TAGS] + types
    if marked_down:
        tags.append("Sale")
    return TagNormalizer().normalize([*_genders(product.item_name, departments, page_tags), *tags])


class PsychoBunnyScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.psychobunny.com"

    card_selectors = [CARD]
    name_selectors = ["h3"]
    link_selectors = ['h3 a[href*="/products/"]']
    # No ready_selector: the grid comes with the page but is hidden behind the other one, so a
    # wait for it to show only runs out.

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Product address -> (departments, categories) of its card, for tag_product.
        self._card_facts: dict[str, tuple[list[str], list[str]]] = {}

    async def scrape(self, page, url: str, tags: list[str], *args, **kwargs):
        products = await super().scrape(page, url, tags, *args, **kwargs)
        for product in products:
            self.tag_product(product, tags)
            product.categories = [{"url": url, "tags": list(product.tags)}]
        return products

    def parse_html(self, soup: BeautifulSoup, tags: list[str]) -> list[Product]:
        products = []
        for card in self.find_cards(soup):
            name = self.extract_name(card)
            link = self.extract_link(card)
            if not name or not link or _NOT_PRODUCTS.search(name):
                continue
            price = self.extract_price(card)
            parsed = parse_price(price)
            words = unique_words_from_texts(
                [name, *_card_tags(card, "color"), *_card_tags(card, "fabric")]
            )
            self._card_facts[link] = (
                _card_tags(card, "department"),
                _card_tags(card, "category"),
            )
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
                    item_descriptions=merge_unique_word_lists(words),
                    sizes=self.extract_sizes(card),
                )
            )
        return products

    def tag_product(self, product: Product, page_tags: list[str]) -> None:
        """Give a parsed product the gender and type that its card states."""
        departments, categories = self._card_facts.get(product.item_link or "", ([], []))
        product.tags = _product_tags(product, departments, categories, page_tags)

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the original price in front of it on a marked-down card.

        A card holds a "Regular price" block and a marked-down block, and hides one of them."""
        block = card.select_one(PRICE)
        if block is None:
            return None
        if "on-sale" not in block.get_attribute_list("class"):
            return _first_amount(block)
        was = block.select_one("s")
        if was is None or was.parent is None:
            return None
        box = was.find_parent("div")
        current, original = _first_amount(box), was.get_text(strip=True)
        if not current or not original or current == original:
            return current
        return f"{original} {current}"

    def extract_link(self, card: Tag) -> str | None:
        """The plain product address, without the category it was reached from."""
        link = super().extract_link(card)
        if not link:
            return None
        parts = urlsplit(link)
        handle = parts.path.rstrip("/").rsplit("/", 1)[-1]
        return urlunsplit((parts.scheme, parts.netloc, f"/products/{handle}", "", ""))

    def extract_images(self, card: Tag) -> list[str]:
        links = []
        for image in card.select(PHOTOS):
            src = image.get("src")
            if not isinstance(src, str) or src.startswith("data:"):
                continue
            link = abs_url(src, self.base_url)
            if link:
                links.append(_store_photo(link))
        return list(dict.fromkeys(links))

    def extract_sizes(self, card: Tag) -> list[dict]:
        pairs = []
        for button in card.select(SIZE_BUTTONS):
            label = _NUMBERED_SIZE.sub("", button.get_text(strip=True))
            aged = _AGED_SIZE.match(label)
            pairs.append((aged[1] if aged else label, not button.has_attr("disabled")))
        return merge_sizes(pairs)

    def next_page_url(self, soup: BeautifulSoup, current_url: str) -> str | None:
        """The link to the page number after this one; the last page has none."""
        current = urlsplit(current_url)
        number = int(parse_qs(current.query).get("page", ["1"])[0])
        for link in soup.select('a[href*="page="]'):
            target = abs_url(str(link["href"]), self.base_url)
            parts = urlsplit(target or "")
            if parts.path == current.path and parse_qs(parts.query).get("page") == [
                str(number + 1)
            ]:
                return target
        return None


def _first_amount(element: Tag | None) -> str | None:
    """The first price text that is not struck through."""
    if element is None:
        return None
    for text in element.find_all(string=re.compile(r"\$\d")):
        if text.find_parent("s") is None:
            return text.strip()
    return None


def _store_photo(url: str) -> str:
    """The store's own address of a photo, at a width that suits a phone screen."""
    url = _PROXY.sub("https://", url)
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    version = query.get("v", [""])[0]
    wanted = f"v={version}&width={PHOTO_WIDTH}" if version else f"width={PHOTO_WIDTH}"
    return urlunsplit(parts._replace(query=wanted))
