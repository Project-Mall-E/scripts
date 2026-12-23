"""Product page (PDP) stage: read the schema.org Product JSON-LD a product page publishes.

`parse_jsonld_product` is store-neutral. `PdpEnricher` opens the page of each product that needs
it, behind the crawl guard, and copies the facts onto the Product. A page that fails (block,
timeout, no JSON-LD) leaves the product without `pdp_fetched_at`, so a later run tries it again.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from bs4 import BeautifulSoup
from playwright.async_api import Error as PlaywrightError

from ..models import Product
from ..utils.crawl_guard import (
    DEFAULT_SUSPECT_BLOCK_BYTES,
    CrawlGuard,
    StoreStopped,
    domain_of,
    loaded_page_block_reason,
)
from ..utils.logger import get_logger
from ..utils.urls import abs_url
from .parsing import parse_price
from .structured import _load_json, _offers, _walk

logger = get_logger(__name__)

IN_STOCK = ("instock", "limitedavailability", "onlineonly", "instoreonly")
OUT_OF_STOCK = ("outofstock", "soldout", "discontinued")
LIST_PRICE_TYPES = ("listprice", "strikethroughprice", "msrp", "srp")


def _text(value: Any) -> str | None:
    """A string from a JSON-LD value: a string, a {"name": ...} object, or a list of those."""
    if isinstance(value, dict):
        value = value.get("name") or value.get("value")
    if isinstance(value, list):
        parts = [t for t in (_text(v) for v in value) if t]
        return ", ".join(dict.fromkeys(parts)) or None
    if isinstance(value, str):
        return " ".join(value.split()) or None
    return None


def _decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    return parse_price(str(value).strip()).current


def _prices(product: dict) -> tuple[Decimal | None, Decimal | None, str | None]:
    """(sale_price, list_price, currency). sale is the lowest offer price; list is set only
    when a higher struck-through price (priceSpecification of a list type) or highPrice is given."""
    sale: Decimal | None = None
    currency: str | None = None
    listed: list[Decimal] = []
    for offer in _offers(product):
        specs = offer.get("priceSpecification")
        specs = specs if isinstance(specs, list) else [specs] if isinstance(specs, dict) else []
        current_spec: dict = {}
        for spec in specs:
            if not isinstance(spec, dict):
                continue
            kind = str(spec.get("priceType") or "").rsplit("/", 1)[-1].lower()
            if kind in LIST_PRICE_TYPES:
                amount = _decimal(spec.get("price"))
                if amount is not None:
                    listed.append(amount)
            elif not current_spec:
                current_spec = spec
        amount = _decimal(offer.get("price", offer.get("lowPrice", current_spec.get("price"))))
        if amount is not None and (sale is None or amount < sale):
            sale = amount
            code = offer.get("priceCurrency") or current_spec.get("priceCurrency")
            currency = code if isinstance(code, str) and code else currency
        high = _decimal(offer.get("highPrice"))
        if high is not None:
            listed.append(high)
    list_price = max(listed) if listed else None
    if list_price is not None and (sale is None or list_price <= sale):
        list_price = None
    return sale, list_price, currency


def _in_stock(product: dict) -> bool | None:
    seen: list[bool] = []
    for offer in _offers(product):
        availability = offer.get("availability")
        if isinstance(availability, dict):
            availability = availability.get("@id")
        if not isinstance(availability, str):
            continue
        tail = availability.rsplit("/", 1)[-1].lower()
        if tail in IN_STOCK:
            seen.append(True)
        elif tail in OUT_OF_STOCK:
            seen.append(False)
    if not seen:
        return None
    return any(seen)


def _width(item: dict) -> int | None:
    width = item.get("width")
    if isinstance(width, dict):
        width = width.get("value")
    try:
        number = int(float(str(width).strip().split()[0]))
    except (ValueError, IndexError):
        return None
    return number if number > 0 else None


def _images(product: dict, base_url: str) -> list[dict]:
    value = product.get("image")
    items = value if isinstance(value, list) else [value]
    images: list[dict] = []
    seen: set[str] = set()
    for item in items:
        width = None
        if isinstance(item, dict):
            width = _width(item)
            item = item.get("url") or item.get("contentUrl")
        if not isinstance(item, str):
            continue
        url = abs_url(item, base_url)
        if not url or url in seen:
            continue
        seen.add(url)
        images.append({"url": url, "view": None, "width": width, "position": len(images) + 1})
    return images


def parse_jsonld_product(html: str, base_url: str = "") -> dict[str, Any]:
    """Facts from the first schema.org Product in the page's `application/ld+json` blocks.

    Looks inside lists and `@graph`. Returns a dict with name, description, sku, brand,
    color_name, material, images, sale_price, list_price, currency and in_stock; a field the
    page does not give is None (images: empty list). Returns {} when there is no Product.
    """
    soup = BeautifulSoup(html or "", "html.parser")
    nodes: list[dict] = []
    for tag in soup.find_all("script", type="application/ld+json"):
        _walk(_load_json(tag.string or tag.get_text()), nodes)
    if not nodes:
        return {}
    node = nodes[0]
    sale, listed, currency = _prices(node)
    sku = node.get("sku")
    return {
        "name": _text(node.get("name")),
        "description": _text(node.get("description")),
        "sku": str(sku).strip() if isinstance(sku, str | int) and str(sku).strip() else None,
        "brand": _text(node.get("brand")),
        "color_name": _text(node.get("color")),
        "material": _text(node.get("material")),
        "images": _images(node, base_url),
        "sale_price": sale,
        "list_price": listed,
        "currency": currency,
        "in_stock": _in_stock(node),
    }


def apply_pdp(product: Product, facts: dict[str, Any], fetched_at: datetime | None = None) -> None:
    """Copy parsed page facts onto the product and stamp pdp_fetched_at.

    Listing facts stay when the page gives none. item_image_links is refilled from the page
    images (kept until the app reads product_images)."""
    for name in (
        "description",
        "brand",
        "sku",
        "color_name",
        "material",
        "list_price",
        "sale_price",
        "in_stock",
    ):
        setattr(product, name, facts.get(name))
    if facts.get("images"):
        product.product_images = list(facts["images"])
        product.item_image_links = [i["url"] for i in facts["images"]]
    if product.currency is None:
        product.currency = facts.get("currency")
    product.pdp_fetched_at = (fetched_at or datetime.now(UTC)).isoformat()


@dataclass
class PdpStats:
    fetched: int = 0  # product pages read and stamped
    failed: int = 0  # page failed (timeout, block, no JSON-LD): tried again on a later run
    skipped: int = 0  # not needed, or fetched recently


class PdpEnricher:
    """Opens product pages for one store, in the store's browser page, behind the guard."""

    def __init__(
        self,
        store_name: str,
        guard: CrawlGuard,
        page_wait_seconds: float = 2.5,
        timeout_ms: float = 30000,
        html_sink: Callable[[str, str], None] | None = None,
        gallery: Callable[[BeautifulSoup], list[dict]] | None = None,
        suspect_block_bytes: int = DEFAULT_SUSPECT_BLOCK_BYTES,
    ):
        self.store_name = store_name
        self.guard = guard
        self.page_wait_seconds = page_wait_seconds
        self.timeout_ms = timeout_ms
        self.suspect_block_bytes = suspect_block_bytes
        self.html_sink = html_sink
        self.gallery = gallery  # the store's gallery_images(soup); None keeps the JSON-LD images
        self.stats = PdpStats()

    async def enrich(
        self, page, products: list[Product], needs: Callable[[Product], bool] | None = None
    ) -> PdpStats:
        """Read the page of each product for which needs(product) is true (default: all)."""
        for product in products:
            link = product.item_link
            if not link or (needs is not None and not needs(product)):
                self.stats.skipped += 1
                continue
            if self.guard.should_skip(self.store_name, link):
                self.stats.skipped += 1
                continue
            try:
                done = await self._enrich_one(page, product, link)
            except StoreStopped as e:
                logger.warning("[%s] Product pages stopped: %s", self.store_name, e.reason)
                break
            if done:
                self.stats.fetched += 1
            else:
                self.stats.failed += 1
        logger.info(
            "[%s] Product pages: %d read, %d failed, %d skipped",
            self.store_name,
            self.stats.fetched,
            self.stats.failed,
            self.stats.skipped,
        )
        return self.stats

    async def _enrich_one(self, page, product: Product, link: str) -> bool:
        """True when the page was read and had a Product. A block is retried with backoff."""
        attempt = 0
        while True:
            await self.guard.before_page(self.store_name, domain_of(link))
            try:
                response = await page.goto(
                    link, wait_until="domcontentloaded", timeout=self.timeout_ms
                )
                await asyncio.sleep(self.page_wait_seconds)
                html = await page.content()
            except (PlaywrightError, TimeoutError, OSError) as e:  # this product only
                logger.warning("[%s] Product page %s failed: %s", self.store_name, link, e)
                return False
            if self.html_sink is not None:
                self.html_sink(link, html)
            soup = BeautifulSoup(html, "html.parser")
            title = soup.title
            reason = loaded_page_block_reason(
                getattr(response, "status", None),
                title.get_text() if title else None,
                html,
                self.suspect_block_bytes,
            )
            if reason:
                if not await self.guard.backoff(self.store_name, attempt, reason):
                    raise StoreStopped(
                        self.store_name, self.guard.is_stopped(self.store_name) or reason
                    )
                attempt += 1
                continue
            facts = parse_jsonld_product(html, link)
            if not facts:
                logger.warning("[%s] No product JSON-LD on %s", self.store_name, link)
                return False
            if self.gallery is not None:
                gallery = self.gallery(soup)
                if gallery:  # the store's own gallery beats the JSON-LD image list
                    facts["images"] = gallery
            apply_pdp(product, facts)
            self.guard.mark_fetched(link)
            return True
