"""Tests for utils.price_text and its use by the product model."""

from decimal import Decimal

import pytest

from get_store_url_and_tags.models import Product
from get_store_url_and_tags.scraping.parsing import parse_price
from get_store_url_and_tags.utils.price_text import clean_price_text


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    [
        ("Was $100, now $70$100$70", "$100 $70"),
        ("Was $44.95, now $33.71", "$44.95 $33.71"),
        ("Was $110, now $82.50$110$82.50", "$110 $82.50"),
        ("Was 55, now 38.5$55$38.50", "$55 $38.50"),
        ("Was $1,100, now $900$1,100$900", "$1,100 $900"),
        ("Now:$107.99 — $199.99", "$107.99 — $199.99"),
        ("Was $80, now $60$60", "$80 $60"),
        ("Was $50, now $25 50% off $25", "$50 $25"),
        ("$65", "$65"),
        ("$25$25", "$25$25"),
        ("From $12", "From $12"),
        ("100 USD", "100 USD"),
        ("", ""),
        (None, None),
    ],
)
def test_clean_price_text(raw, cleaned) -> None:
    assert clean_price_text(raw) == cleaned


@pytest.mark.parametrize(
    "raw",
    ["Was $100, now $70$100$70", "Was $44.95, now $33.71", "Was 55, now 38.5$55$38.50"],
)
def test_cleaned_text_parses_to_the_same_amounts(raw) -> None:
    before, after = parse_price(raw), parse_price(clean_price_text(raw))
    assert (after.current, after.original) == (before.current, before.original)
    assert after.original is not None


def test_product_cleans_the_price_of_any_store() -> None:
    product = Product(
        store="NewStore",
        item_name="Tee",
        item_image_links=[],
        item_link=None,
        price="Was $30, now $20$30$20",
        tags=[],
        price_amount=Decimal("20"),
        original_price_amount=Decimal("30"),
    )
    assert product.price == "$30 $20"
    assert (product.price_amount, product.original_price_amount) == (Decimal("20"), Decimal("30"))
