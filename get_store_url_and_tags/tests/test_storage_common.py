"""Tests for storage.common.item_to_dict."""

import json
from decimal import Decimal

from get_store_url_and_tags.models.product import Product
from get_store_url_and_tags.storage.common import item_to_dict


def test_item_to_dict_includes_numeric_price_fields_as_json_safe_numbers() -> None:
    p = Product(
        store="S",
        item_name="X",
        item_image_links=[],
        item_link="u",
        price="$49.95$29.95",
        tags=[],
        price_amount=Decimal("29.95"),
        original_price_amount=Decimal("49.95"),
        currency="USD",
    )
    data = item_to_dict(p)
    assert data["price"] == "$49.95$29.95"
    assert data["price_amount"] == 29.95
    assert data["original_price_amount"] == 49.95
    assert data["currency"] == "USD"
    json.dumps(data)


def test_item_to_dict_keeps_missing_prices_as_none() -> None:
    p = Product(store="S", item_name="X", item_image_links=[], item_link="u", price=None, tags=[])
    data = item_to_dict(p)
    assert data["price_amount"] is None
    assert data["original_price_amount"] is None
