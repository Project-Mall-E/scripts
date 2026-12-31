"""Alo Yoga (Shopify) product listing scraper.

Every page of a category is read from the collection's public
`products.json?limit=15&page=N` feed (robots.txt allows it). The category page's JSON-LD is not
used: it gives no old price, it is the same on every ?page=N, and it lists products in another
order than the feed. A browser shows the feed's JSON in a <pre> block. A feed page with fewer
than 15 products is the last one; after a full last page, the empty feed page that follows ends
the category. parse_html still reads a saved category page through its JSON-LD.
"""

import json
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qs, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from ...models import Product
from ..base import BaseScraper
from ..structured import StructuredScraper

STORE_NAME = "AloYoga"
PAGE_SIZE = 15  # products on one category page; the feed uses the same size so pages line up
FEED_SUFFIX = "/products.json"


def _feed_url(current_url: str, page: int) -> str:
    parts = urlsplit(current_url)
    path = parts.path.rstrip("/")
    if not path.endswith(FEED_SUFFIX):
        path += FEED_SUFFIX
    return urlunsplit((parts.scheme, parts.netloc, path, f"limit={PAGE_SIZE}&page={page}", ""))


def _plain(amount: Decimal) -> str:
    """138.00 -> "138", 138.50 -> "138.50": the same text the JSON-LD gives."""
    return str(int(amount)) if amount == amount.to_integral_value() else str(amount)


def _amount(value: object) -> Decimal | None:
    """A feed price such as "208.00" as a number; None when it is absent or not a number."""
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _feed_json(soup: BeautifulSoup) -> dict | None:
    """The products.json payload when the page is that feed (JSON shown in a <pre>), else None."""
    pre = soup.find("pre")
    if pre is None:
        return None
    try:
        data = json.loads(pre.get_text())
    except ValueError:
        return None
    return data if isinstance(data, dict) and isinstance(data.get("products"), list) else None


class AloYogaScraper(BaseScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.aloyoga.com"
    shopify_size_feed = True

    def parse_html(self, soup: BeautifulSoup, tags: list[str]) -> list[Product]:
        feed = _feed_json(soup)
        if feed is None:
            return StructuredScraper(self.store_name).parse_html(soup, tags)
        return [p for p in (self._from_feed(item, tags) for item in feed["products"]) if p]

    def _from_feed(self, item: dict, tags: list[str]) -> Product | None:
        handle, title = item.get("handle"), item.get("title")
        if not handle or not title:
            return None
        prices = []  # (current, old) of each variant that has a current price
        for variant in item.get("variants") or []:
            current = _amount(variant.get("price"))
            if current is not None:
                prices.append((current, _amount(variant.get("compare_at_price"))))
        amount, was = min(prices, key=lambda pair: pair[0]) if prices else (None, None)
        original = was if amount is not None and was is not None and was > amount else None
        images = [i["src"] for i in item.get("images") or [] if i.get("src")]
        return Product(
            store=self.store_name,
            item_name=title.strip(),
            item_image_links=list(dict.fromkeys(images)),
            item_link=f"{self.base_url}/products/{handle}",
            price=f"{_plain(amount)} USD" if amount is not None else None,
            price_amount=amount,
            original_price_amount=original,
            currency="USD" if amount is not None else None,
            tags=tags,
        )

    def first_page_url(self, url: str) -> str:
        return _feed_url(url, 1)

    def next_page_url(self, soup: BeautifulSoup, current_url: str) -> str | None:
        """From a full feed page: the next feed page. From a page that is no feed: feed page 2."""
        feed = _feed_json(soup)
        if feed is None:
            return _feed_url(current_url, 2)
        if len(feed["products"]) < PAGE_SIZE:  # raw count: the parser may drop some
            return None
        page = parse_qs(urlsplit(current_url).query).get("page", ["1"])[0]
        return _feed_url(current_url, int(page) + 1) if page.isdigit() else None

    def is_normal_end(self, soup: BeautifulSoup) -> bool:
        feed = _feed_json(soup)
        return feed is not None and not feed["products"]
