"""Johnnie-O (johnnie-o.com) product listing scraper.

A category page holds its whole list as data in the server's HTML, but draws only the first
cards until the page's scripts have run, and then redraws them. So the parser reads the drawn
cards, and uses the data for how many cards to wait for, how many pages there are
("?page=N") and whom a product is for.

One card is drawn per color. Cards of one style link the same product with a different
"?color=", so a product is the address without the query: its colors are not saved apart.
"""

import json
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from bs4.element import Tag
from playwright.async_api import Error as PlaywrightError

from ...models import Product
from ...tagging import TagNormalizer
from ...tagging.size_ranges import name_types
from ...tagging.vocabulary import TAG_VOCABULARY
from ...utils.logger import get_logger
from ...utils.urls import abs_url
from ..card_scraper import CardScraper

logger = get_logger(__name__)

STORE_NAME = "JohnnieO"
# A card of the category's grid. A page also holds a slider of other products, drawn with the
# same card, and a small category is mostly slider.
CARD = ".plp--products--row div.product-card--inner"
PHOTOS = ".product-card--image-container picture img"
PHOTO_WIDTH = "1080"
WAIT_STEP_MS = 500
# The redraw shows only the first cards for a moment, so the count must hold this long.
STEADY_STEPS = 4
MAX_WAIT_STEPS = 40

# The data's "Gender:" and "Department:" tags.
_DATA_GENDERS = {"men": "Mens", "women": "Womens", "boys": "Kids", "girls": "Kids"}
_GENDERS = ("Mens", "Womens", "Kids")
# Not goods to wear or carry.
_NOT_PRODUCTS = re.compile(r"\bgift ?(?:cards?|box)\b", re.IGNORECASE)
# What a name says about whom it is for, when the page's address does not.
_NAME_GENDERS = (
    ("Womens", re.compile(r"\bwom[ae]n(?:['’]?s)?\b", re.IGNORECASE)),
    ("Kids", re.compile(r"\bjr\b|\bboys?\b", re.IGNORECASE)),
)
# The kinds of goods that the shared name reader does not know. The first that matches wins.
_NAME_TYPES = tuple(
    (re.compile(pattern, re.IGNORECASE), types)
    for pattern, types in (
        (r"\b(?:sneakers?|loafers?|moccasins?|sandals?|boots?|runners?)\b", ["Shoes"]),
        (r"\b(?:bags?|totes?|backpacks?|duffel)\b", ["Bags", "Accessories"]),
        (r"\b(?:belts?|hats?|caps?|beanies?|sunglasses|socks?|wrap)\b", ["Accessories"]),
        (r"\btrunks?\b", ["Swimwear"]),
        (r"\bshacket\b", ["Outerwear"]),
        (r"\bsport coat\b", ["Outerwear"]),
        (r"\brobe\b", ["Sleepwear"]),
        (r"(?:1/4|1/2|\bquarter|\bhalf)[ -]?zip\b", ["Sweaters"]),
        (r"\b(?:popover|button[ -]down)\b", ["Tops"]),
        (r"\bsweatpants?\b", ["Bottoms"]),
        (r"\bcrew$", ["Sweaters"]),
    )
)
# The page tags that name a kind of goods.
_PAGE_TYPE_TAGS = frozenset(TAG_VOCABULARY["category"])
_STREAM = re.compile(r'streamController\.enqueue\(("(?:[^"\\]|\\.)*")\)')


def _types(name: str) -> list[str]:
    """The clothing types that a product name states, or none."""
    found = name_types(name)
    for pattern, types in _NAME_TYPES:
        # "Shirt Jacket" keeps the shared reader's answer; these fill in where it has none,
        # and "Half Elastic Swim Trunks" and "Sport Coat" are read here first.
        if pattern.search(name) and (not found or types in (["Swimwear"], ["Outerwear"])):
            return types
    return found


@dataclass
class PageData:
    """What the server's data says about one category page."""

    cards: int = 0
    pages: int = 1
    # Product handle and name -> the genders its tags state.
    genders: dict[str, set[str]] = field(default_factory=dict)


def read_page_data(html: str) -> PageData | None:
    """The category's data from the page's HTML, or None when the page holds none.

    The data is one flat list, in which an object {"_1": 2} means {values[1]: values[2]}."""
    found = _STREAM.search(html)
    if not found:
        return None
    try:
        values = json.loads(json.loads(found[1]).split("\n", 1)[0])
    except ValueError:
        return None

    def at(index):
        return values[index] if 0 <= index < len(values) else None

    def fields(value) -> dict:
        if not isinstance(value, dict):
            return {}
        return {at(int(key[1:])): index for key, index in value.items()}

    data = None
    for value in values:
        entry = fields(value)
        if {"nodes", "pageInfo", "filters"} <= entry.keys():
            nodes = at(entry["nodes"]) or []
            data = PageData(cards=len(nodes))
            for index in nodes:
                node = fields(at(index))
                tags = [at(i) for i in at(node.get("tags", -1)) or []]
                pairs = (str(t).partition(":") for t in tags)
                stated = {
                    _DATA_GENDERS[value.lower()]
                    for key, _, value in pairs
                    if key in ("Gender", "Department") and value.lower() in _DATA_GENDERS
                }
                for key in ("handle", "title"):
                    if stated and (name := at(node.get(key, -1))):
                        data.genders.setdefault(str(name), set()).update(stated)
            break
    if data is None:
        return None
    for value in values:
        entry = fields(value)
        if "pagination" in entry:
            count = at(fields(at(entry["pagination"])).get("pageCount", -1))
            if isinstance(count, int):
                data.pages = count
                break
    return data


class JohnnieOScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.johnnie-o.com"

    card_selectors = [CARD]
    name_selectors = ["h3.product-card--title"]
    link_selectors = ['h3.product-card--title a[href*="/products/"]']
    ready_selector = CARD

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Product address -> the genders the data states for it, for tag_product.
        self._stated: dict[str, set[str]] = {}

    async def wait_until_settled(self, page) -> None:
        """Wait until all the cards that the data lists are drawn and stay drawn."""
        data = read_page_data(await page.content())
        wanted = data.cards if data else 0
        count, steady = 0, 0
        try:
            for _ in range(MAX_WAIT_STEPS):
                now = await page.locator(CARD).count()
                steady = steady + 1 if now == count else 0
                count = now
                if count >= wanted and steady >= STEADY_STEPS:
                    return
                await page.wait_for_timeout(WAIT_STEP_MS)
        except PlaywrightError as error:
            logger.warning("[%s] Could not count the cards: %s", STORE_NAME, error)
            return
        logger.warning("[%s] Only %d of %d cards were drawn", STORE_NAME, count, wanted)

    def parse_html(self, soup: BeautifulSoup, tags: list[str]) -> list[Product]:
        data = read_page_data(str(soup)) or PageData()
        products = [
            p for p in super().parse_html(soup, tags) if not _NOT_PRODUCTS.search(p.item_name)
        ]
        for product in products:
            handle = (product.item_link or "").rsplit("/", 1)[-1]
            stated = data.genders.get(handle) or data.genders.get(product.item_name)
            if stated:
                self._stated[product.item_link or ""] = stated
        return products

    async def scrape(self, page, url: str, tags: list[str], *args, **kwargs):
        products = await super().scrape(page, url, tags, *args, **kwargs)
        for product in products:
            self.tag_product(product, tags)
            product.categories = [{"url": url, "tags": list(product.tags)}]
        return products

    def tag_product(self, product: Product, page_tags: list[str]) -> None:
        """Make the page's tags fit one parsed product.

        Gender: the page's address says it, else the name, else the data, else men. Type: the
        name, else the page. "Sale" holds only for a product whose card shows the old price."""
        name = product.item_name
        genders = [g for g in _GENDERS if g in page_tags]
        if not genders:
            genders = [g for g, pattern in _NAME_GENDERS if pattern.search(name)][:1]
        if not genders:
            stated = self._stated.get(product.item_link or "", set())
            genders = [g for g in _GENDERS if g in stated] or ["Mens"]
        marked_down = product.original_price_amount is not None
        tags = [t for t in page_tags if t not in _GENDERS and t != "Sale"]
        if types := _types(name):
            tags = [t for t in tags if t not in _PAGE_TYPE_TAGS] + types
        if marked_down:
            tags.append("Sale")
        product.tags = TagNormalizer().normalize([*genders, *tags])

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the original price in front of it on a marked-down card."""
        current = card.select_one(".product-card--price")
        if current is None:
            return None
        price = current.get_text(strip=True)
        was = card.select_one(".product--compare-at-price")
        original = was.get_text(strip=True) if was else ""
        if not price or not original or original == price:
            return price or None
        return f"{original} {price}"

    def extract_link(self, card: Tag) -> str | None:
        """The plain product address, without the category and the color."""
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
                parts = urlsplit(link)
                query = {k: v[0] for k, v in parse_qs(parts.query).items()}
                query["width"] = PHOTO_WIDTH
                links.append(urlunsplit(parts._replace(query=urlencode(query))))
        return list(dict.fromkeys(links))

    def next_page_url(self, soup: BeautifulSoup, current_url: str) -> str | None:
        """The next page number, while the data says there is one."""
        data = read_page_data(str(soup))
        parts = urlsplit(current_url)
        number = int(parse_qs(parts.query).get("page", ["1"])[0])
        if data is None or number >= data.pages:
            return None
        return urlunsplit(parts._replace(query=f"page={number + 1}"))

    def is_normal_end(self, soup: BeautifulSoup) -> bool:
        data = read_page_data(str(soup))
        return data is not None and data.cards == 0
