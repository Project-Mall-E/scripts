"""SKIMS (skims.com) product listing scraper.

A category page holds its first 24 products in a grid. The site's "View More" link carries
`cursor=` and `direction=`, which robots.txt forbids, so it is never followed. The rest of the
category is asked from the storefront API of the site (`/api/unstable/graphql.json`, a path that
robots.txt does not forbid), from inside the open page and with the public token the page holds.
The answer is put into the page as a JSON block, which is then read like any other page.
The page also shows carousels of recommended products from other categories, so only the cards of
the grid are read.

Most page addresses name no gender. A page is for men or children only when its address says so,
so every other page is tagged "Womens". A few addresses name the wrong clothing type ("boy-shorts"
is underwear) and are corrected here.
"""

import asyncio
import json
from decimal import Decimal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from bs4.element import Tag
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from ...models import Product
from ...utils.logger import get_logger
from ..card_descriptions import unique_words_from_texts
from ..card_scraper import CardScraper

logger = get_logger(__name__)

STORE_NAME = "Skims"
GRID_CARD = 'div.grid-flow-row > div[data-testid="product-card"]'
GENDER_TAGS = frozenset({"Womens", "Mens", "Kids", "Unisex"})

# Pages whose address gives a wrong clothing type.
PAGE_TYPES = {
    "bikini-underwear": "Underwear",
    "boy-shorts": "Underwear",
    "t-shirt-bras": "Underwear",
}
IMAGE_WIDTH = "1080"
SHOP_IMAGES, SITE_IMAGES = "https://cdn.shopify.com/", "https://skims.imgix.net/"

FEED = 'script[data-scraper="category-products"]'
FEED_PAGE_SIZE = 250  # the most the API gives in one answer
FEED_TIMEOUT_MS = 20000
LINE_TAG = "FilterCollection: "  # the product line, for example "Fits Everybody Lace"
_FEED_QUERY = """query ($handle: String!, $size: Int!, $after: String) @inContext(country: US) {
  collection(handle: $handle) {
    products(first: $size, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes {
        handle title availableForSale tags
        priceRange { minVariantPrice { amount } }
        compareAtPriceRange { minVariantPrice { amount } }
        images(first: 2) { nodes { url } }
      }
    }
  }
}"""
# Asks for the next products and leaves them in the page as the only feed block. The block keeps
# the place in the list, so a new page load starts from the beginning. Returns "ok", "end", or
# what went wrong.
_LOAD_FEED_JS = """async ([query, size, selector, timeout]) => {
    const old = document.querySelector(selector);
    if (old && !old.dataset.after) return "end";
    const token = document.documentElement.innerHTML.match(
        /storefrontAccessToken\\W+([0-9a-f]{32})/);
    if (!token) return "no storefront token in the page";
    const handle = location.pathname.replace(/\\/+$/, "").split("/").pop();
    const response = await fetch("/api/unstable/graphql.json", {
        method: "POST",
        headers: {
            "Content-Type": "application/json",
            "X-Shopify-Storefront-Access-Token": token[1],
        },
        body: JSON.stringify(
            {query, variables: {handle, size, after: old ? old.dataset.after : null}}),
        signal: AbortSignal.timeout(timeout),
    });
    if (!response.ok) return `HTTP ${response.status}`;
    const products = (await response.json()).data?.collection?.products;
    if (!products) return "no products in the answer";
    const block = document.createElement("script");
    block.type = "application/json";
    block.dataset.scraper = "category-products";
    block.dataset.after = products.pageInfo.hasNextPage ? products.pageInfo.endCursor : "";
    block.textContent = JSON.stringify(products.nodes).replaceAll("<", "\\u003c");
    old?.remove();
    document.body.append(block);
    return "ok";
}"""


def _phone_size(url: str) -> str:
    """The whole photo at a width that suits a phone screen (the card asks for a cropped one)."""
    parts = urlsplit(url)
    query = {k: v for k, v in parse_qsl(parts.query) if k in ("v", "auto")}
    return urlunsplit(parts._replace(query=urlencode(query | {"w": IMAGE_WIDTH})))


def _site_photo(url: str) -> str:
    """The address the site's own cards use for a photo that the API gives on the shop's CDN."""
    parts = urlsplit(url.replace(SHOP_IMAGES, SITE_IMAGES, 1))
    query = dict(parse_qsl(parts.query)) | {"auto": "format,compress"}
    return _phone_size(urlunsplit(parts._replace(query=urlencode(query))))


def _feed_name(title: str, tags: list[str]) -> str:
    """ "COTTON RIB TANK | SOOT" -> "COTTON RIB tank", as on a card: no colour, and only the
    product line in capitals. A title that does not start with its line is kept in capitals."""
    name = title.rsplit(" | ", 1)[0].strip()
    lines = [t.removeprefix(LINE_TAG) for t in tags if t.startswith(LINE_TAG)]
    for line in sorted(lines, key=len, reverse=True):
        if name.lower().startswith(f"{line.lower()} "):
            return name[: len(line)] + name[len(line) :].lower()
    return name


def _dollars(amount: Decimal) -> str:
    return f"${amount:.0f}" if amount == amount.to_integral_value() else f"${amount:.2f}"


class SkimsScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://skims.com"

    card_selectors = [GRID_CARD]
    link_selectors = ['a[href*="/products/"]']
    ready_selector = GRID_CARD
    image_attrs = ("src",)  # srcset repeats the same photo at many widths

    async def scrape(self, page, url: str, tags: list[str], *args, **kwargs):
        slug = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
        if slug in PAGE_TYPES:
            tags = [t for t in tags if t in GENDER_TAGS] + [PAGE_TYPES[slug]]
        if not GENDER_TAGS.intersection(tags):
            tags = ["Womens", *tags]
        return await super().scrape(page, url, tags, *args, **kwargs)

    def extract_name(self, card: Tag) -> str | None:
        """The product line and the title, for example "SKIMS ULTIMATE balconette push-up bra"."""
        title = card.select_one("h3")
        if title is None or not title.get_text(strip=True):
            return None
        line = title.parent.find("p") if title.parent else None
        return " ".join(e.get_text(" ", strip=True) for e in (line, title) if e).strip()

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the struck-out price in front of it when there is one."""
        row = card.select_one('[data-testid="product-card-price-row"]')
        return (row.get_text(" ", strip=True) or None) if row else None

    def extract_images(self, card: Tag) -> list[str]:
        photos = [img for img in card.select('img[data-testid="media-image"]') if img.get("src")]
        return list(dict.fromkeys(_phone_size(str(img["src"])) for img in photos))

    def parse_html(self, soup: BeautifulSoup, tags: list[str]) -> list[Product]:
        """The products of the feed block when the page has one, else the cards of the grid."""
        block = soup.select_one(FEED)
        if block is None:
            return super().parse_html(soup, tags)
        items = json.loads(block.get_text())
        return [self._from_feed(item, tags) for item in items if item["availableForSale"]]

    def _from_feed(self, item: dict, tags: list[str]) -> Product:
        price = Decimal(item["priceRange"]["minVariantPrice"]["amount"])
        before = Decimal(item["compareAtPriceRange"]["minVariantPrice"]["amount"])
        original = before if before > price else None
        # The API gives the photo without a model first; a card shows the one with a model first.
        photos = [_site_photo(image["url"]) for image in item["images"]["nodes"]]
        name = _feed_name(item["title"], item["tags"])
        return Product(
            store=self.store_name,
            item_name=name,
            item_image_links=list(dict.fromkeys(reversed(photos))),
            item_link=f"{self.base_url}/products/{item['handle']}",
            price=" ".join(_dollars(p) for p in (original, price) if p is not None),
            price_amount=price,
            original_price_amount=original,
            currency="USD",
            tags=tags,
            item_descriptions=unique_words_from_texts([name]),
        )

    async def load_more(self, page: Page, scroll_delay_seconds: float = 0.6) -> bool:
        """Ask the site's API for the next products of this category. False at the end of it."""
        await asyncio.sleep(scroll_delay_seconds)
        try:
            result = await page.evaluate(
                _LOAD_FEED_JS, [_FEED_QUERY, FEED_PAGE_SIZE, FEED, FEED_TIMEOUT_MS]
            )
        except PlaywrightError as exc:
            result = type(exc).__name__
        if result not in ("ok", "end"):
            logger.warning(
                "[%s] Could not read past the products already read on %s (%s)",
                self.store_name,
                page.url,
                result,
            )
        return result == "ok"
