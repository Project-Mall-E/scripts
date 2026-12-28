"""Product page (PDP) stage: read the schema.org Product JSON-LD a product page publishes.

`parse_jsonld_product` is store-neutral. `PdpEnricher` opens the page of each product that needs
it, behind the crawl guard, and copies the facts onto the Product. A page that fails (block,
timeout, no JSON-LD) leaves the product without `pdp_fetched_at`, so a later run tries it again.
"""

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup
from playwright.async_api import Error as PlaywrightError

from ..models import Product
from ..tagging.sizes import merge_sizes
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


def _availability(offer: dict) -> bool | None:
    availability = offer.get("availability")
    if isinstance(availability, dict):
        availability = availability.get("@id")
    if not isinstance(availability, str):
        return None
    tail = availability.rsplit("/", 1)[-1].lower()
    if tail in IN_STOCK:
        return True
    return False if tail in OUT_OF_STOCK else None


def _in_stock(product: dict) -> bool | None:
    seen = [state for offer in _offers(product) if (state := _availability(offer)) is not None]
    if not seen:
        return None
    return any(seen)


def _size_labels(value: Any) -> list[str]:
    """The labels of a JSON-LD `size`: a string, a number, a SizeSpecification or a list."""
    if isinstance(value, list):
        return [label for item in value for label in _size_labels(item)]
    if isinstance(value, dict):
        value = value.get("name") or value.get("value")
    if isinstance(value, str | int | float) and not isinstance(value, bool):
        return [str(value)]
    return []


def _sizes(products: list[dict]) -> list[dict]:
    """Sizes and stock of a product or of its variants. A product that names its size takes the
    stock of its offers; otherwise each offer may name the size itself."""
    pairs: list[tuple[str, bool | None]] = []
    for product in products:
        labels = _size_labels(product.get("size"))
        if labels:
            pairs += [(label, _in_stock(product)) for label in labels]
            continue
        for offer in _offers(product):
            item = offer.get("itemOffered")
            size = offer.get("size") or (item.get("size") if isinstance(item, dict) else None)
            pairs += [(label, _availability(offer)) for label in _size_labels(size)]
    return merge_sizes(pairs)


def _product_groups(node: Any) -> list[dict]:
    """ProductGroup nodes at the top of a JSON-LD value: lists, @graph and mainEntity."""
    if isinstance(node, list):
        return [group for item in node for group in _product_groups(item)]
    if not isinstance(node, dict):
        return []
    kind = node.get("@type")
    if "ProductGroup" in (kind if isinstance(kind, list) else [kind]):
        return [node]
    return _product_groups(node.get("@graph")) + _product_groups(node.get("mainEntity"))


def _variants(group: dict) -> list[dict]:
    value = group.get("hasVariant")
    items = value if isinstance(value, list) else [value]
    return [item for item in items if isinstance(item, dict)]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _own_colour(variants: list[dict], page_url: str) -> list[dict] | None:
    """The variants of the colour that this page shows. A group can list every colour of a style,
    each at its own address, and the address ends with the colour. None when it does not say."""
    colours = {_slug(_text(v.get("color")) or "") for v in variants}
    if len(colours) <= 1:
        return variants
    path = _slug(unquote(urlsplit(page_url).path))
    found = max((c for c in colours if c and path.endswith(f"-{c}")), key=len, default=None)
    if found is None:
        return None
    return [v for v in variants if _slug(_text(v.get("color")) or "") == found]


def _group_as_product(group: dict, variants: list[dict]) -> dict:
    """A ProductGroup read as one product: the offers of the variants, and the first variant's
    value for a field the group does not give."""
    first = variants[0] if variants else {}
    every = variants or _variants(group)
    offers = [offer for variant in every for offer in _offers(variant)]
    return {**first, **group, "offers": offers or group.get("offers")}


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
    color_name, material, images, sale_price, list_price, currency, in_stock and sizes; a field
    the page does not give is None (images and sizes: empty list). A ProductGroup gives the sizes
    of its variants of the page's colour (stock not known when the colour cannot be told).
    Returns {} when there is no Product and no ProductGroup.
    """
    soup = BeautifulSoup(html or "", "html.parser")
    nodes: list[dict] = []
    groups: list[dict] = []
    for tag in soup.find_all("script", type="application/ld+json"):
        data = _load_json(tag.string or tag.get_text())
        _walk(data, nodes)
        groups += _product_groups(data)
    if not nodes and not groups:
        return {}
    variants = _variants(groups[0]) if groups else []
    own = _own_colour(variants, base_url)
    node = nodes[0] if nodes else _group_as_product(groups[0], own or [])
    sale, listed, currency = _prices(node)
    sku = node.get("sku")
    if own is None:  # several colours and no way to tell which: the sizes, but not their stock
        sizes = [{**size, "in_stock": None} for size in _sizes(variants)]
    else:
        sizes = _sizes(own or [node])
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
        "sizes": sizes,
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
    if facts.get("sizes"):  # a page with no sizes keeps those from the listing
        product.sizes = list(facts["sizes"])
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
