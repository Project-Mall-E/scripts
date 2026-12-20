"""Read products from structured data a page already publishes: JSON-LD and embedded app state.

`StructuredScraper` is the generic parser. It has no CSS selectors, so it is used for a store
that sets "parser": "structured" in config/stores.json, and as the fallback for a store with no
registered parser.
"""

import json
from decimal import Decimal
from typing import Any

from bs4 import BeautifulSoup

from ..models import Product
from ..utils.logger import get_logger
from ..utils.urls import abs_url
from .base import BaseScraper
from .parsing import Price, parse_price

logger = get_logger(__name__)

PARSER_STRUCTURED = "structured"


def _load_json(text: str | None) -> Any | None:
    if not text or not text.strip():
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def extract_embedded_json(soup: BeautifulSoup, script_id: str) -> Any | None:
    """Parsed JSON of the <script id=script_id> tag (for example __NEXT_DATA__), or None."""
    tag = soup.find("script", id=script_id)
    if tag is None:
        return None
    data = _load_json(tag.string or tag.get_text())
    if data is None:
        logger.warning("Script %r holds no valid JSON", script_id)
    return data


def _types(node: dict) -> list[str]:
    value = node.get("@type")
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return []


def _walk(node: Any, found: list[dict]) -> None:
    """Collect Product nodes from a JSON-LD value: lists, @graph, mainEntity, ItemList and ListItem."""
    if isinstance(node, list):
        for item in node:
            _walk(item, found)
        return
    if not isinstance(node, dict):
        return
    types = _types(node)
    if "Product" in types:
        found.append(node)
        return
    if "@graph" in node:
        _walk(node["@graph"], found)
    if "mainEntity" in node:  # CollectionPage / WebPage wrapping an ItemList
        _walk(node["mainEntity"], found)
    if "ItemList" in types or "itemListElement" in node:
        _walk(node.get("itemListElement"), found)
    if "ListItem" in types:
        _walk(node.get("item"), found)


def _offers(product: dict) -> list[dict]:
    offers = product.get("offers")
    if isinstance(offers, dict):
        nested = offers.get("offers")
        return [o for o in nested if isinstance(o, dict)] if isinstance(nested, list) else [offers]
    if isinstance(offers, list):
        return [o for o in offers if isinstance(o, dict)]
    return []


def _price_of(product: dict) -> Price:
    """Lowest offer price as a Price. offers.price / lowPrice and priceCurrency are used."""
    best: Price | None = None
    for offer in _offers(product):
        spec = offer.get("priceSpecification")
        spec = spec if isinstance(spec, dict) else {}
        raw = offer.get("price", offer.get("lowPrice", spec.get("price")))
        if raw is None or isinstance(raw, bool):
            continue
        currency = offer.get("priceCurrency") or spec.get("priceCurrency")
        text = str(raw).strip()
        parsed = parse_price(text)
        if parsed.current is None:
            continue
        price = Price(
            current=parsed.current,
            currency=currency if isinstance(currency, str) and currency else parsed.currency,
            raw=text,
        )
        if best is None or (best.current is not None and parsed.current < best.current):
            best = price
    return best or Price()


def _images(product: dict, base_url: str) -> list[str]:
    value = product.get("image")
    items = value if isinstance(value, list) else [value]
    urls: list[str] = []
    for item in items:
        if isinstance(item, dict):
            item = item.get("url") or item.get("contentUrl")
        if isinstance(item, str):
            url = abs_url(item, base_url)
            if url:
                urls.append(url)
    return list(dict.fromkeys(urls))


def _link(product: dict, base_url: str) -> str | None:
    link = product.get("url")
    if not link:
        offers = _offers(product)
        link = offers[0].get("url") if offers else None
    return abs_url(link, base_url) if isinstance(link, str) else None


def extract_json_ld_products(soup: BeautifulSoup, base_url: str = "") -> list[dict[str, Any]]:
    """Products from every JSON-LD block: Product, ItemList of Products, and @graph.

    Each result has name, link, price (Decimal or None), currency and images. An ItemList that
    holds only URLs gives nothing: product pages are not fetched. Invalid JSON is skipped.
    """
    nodes: list[dict] = []
    for tag in soup.find_all("script", type="application/ld+json"):
        _walk(_load_json(tag.string or tag.get_text()), nodes)

    results: list[dict[str, Any]] = []
    for node in nodes:
        name = node.get("name")
        price = _price_of(node)
        results.append(
            {
                "name": name.strip() if isinstance(name, str) else None,
                "link": _link(node, base_url),
                "price": price.current,
                "currency": price.currency,
                "price_text": price.raw,
                "images": _images(node, base_url),
            }
        )
    return results


def _price_text(amount: Decimal, currency: str | None) -> str:
    return f"{amount} {currency}" if currency else str(amount)


class StructuredScraper(BaseScraper, register=False):
    """Generic parser that reads JSON-LD products from the page."""

    def __init__(self, store_name: str):
        super().__init__(store_name)

    def parse_html(self, soup: BeautifulSoup, tags: list[str]) -> list[Product]:
        products = []
        for item in extract_json_ld_products(soup, self.base_url):
            amount = item["price"]
            products.append(
                Product(
                    store=self.store_name,
                    item_name=item["name"] or "",
                    item_image_links=item["images"],
                    item_link=item["link"],
                    price=_price_text(amount, item["currency"]) if amount is not None else None,
                    price_amount=amount,
                    currency=item["currency"],
                    tags=tags,
                )
            )
        return products
