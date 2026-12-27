"""Scraped product model."""

from dataclasses import dataclass, field
from decimal import Decimal

from ..utils.price_text import clean_price_text


@dataclass
class Product:
    """
    A scraped clothing item.

    item_descriptions holds unique lowercase words tokenized from listing-card
    facet text (e.g. color, fit, fabric), distinct from category tags.
    price is the display string, without screen-reader words such as "Was"; price_amount, original_price_amount and currency
    are the numbers parsed from it (original is the list price when on sale).
    categories lists every category page the item was seen on, as {"url": ..., "tags": [...]}.

    The fields from description down come from the product page (see scraping/pdp.py) and stay
    empty until that page is read. pdp_fetched_at (ISO 8601, UTC) is set only after a page was
    read, so a product whose page failed is tried again on a later run. sale_price is what the
    shopper pays now; list_price is set only when the page also shows a higher struck-through price.
    sizes holds {"label", "system", "value", "in_stock"} (see tagging/sizes.py; in_stock None is
    not known). size_ranges are the ranges the name states and sized_ranges those the sizes in stock
    give; each category may also hold "size_ranges" (see tagging/size_ranges.py).
    style_group_id is shared by the colour variants of one style (see BaseScraper.style_group_id).
    product_images holds {"url", "view", "width", "position"} for each photo on the page.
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
    description: str | None = None
    brand: str | None = None
    sku: str | None = None
    color_name: str | None = None
    style_group_id: str | None = None
    material: str | None = None
    list_price: Decimal | None = None
    sale_price: Decimal | None = None
    in_stock: bool | None = None
    pdp_fetched_at: str | None = None
    product_images: list[dict] = field(default_factory=list)
    sizes: list[dict] = field(default_factory=list)
    size_ranges: list[str] = field(default_factory=list)
    sized_ranges: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        # Cleaned here so that no scraper, old or new, can save the screen-reader words.
        self.price = clean_price_text(self.price)
