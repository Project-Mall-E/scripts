"""Scraped product model."""

from dataclasses import dataclass, field
from decimal import Decimal


@dataclass
class Product:
    """
    A scraped clothing item.

    item_descriptions holds unique lowercase words tokenized from listing-card
    facet text (e.g. color, fit, fabric), distinct from category tags.
    price keeps the raw display string; price_amount, original_price_amount and currency
    are the numbers parsed from it (original is the list price when on sale).
    categories lists every category page the item was seen on, as {"url": ..., "tags": [...]}.
    """

    store: str
    item_name: str
    item_image_links: list[str]
    item_link: str | None
    price: str | None
    tags: list
    item_descriptions: list[str] = field(default_factory=list)
    price_amount: Decimal | None = None
    original_price_amount: Decimal | None = None
    currency: str | None = None
    categories: list[dict] = field(default_factory=list)
