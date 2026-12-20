"""Tests for scraping.parsing."""

from decimal import Decimal

import pytest
from bs4 import BeautifulSoup

from get_store_url_and_tags.scraping.parsing import (
    Price,
    class_contains,
    first_match,
    parse_price,
)

BASE = "https://www.shop.example"


def _card(html: str):
    return BeautifulSoup(f"<div>{html}</div>", "html.parser").div


def test_first_match_tries_selectors_in_order() -> None:
    card = _card('<span class="b">second</span><h3>first</h3>')
    assert first_match(card, ["h3", "span.b"]).text == "first"
    assert first_match(card, ["span.b", "h3"]).text == "second"


def test_first_match_skips_misses_and_returns_none() -> None:
    card = _card("<p>x</p>")
    assert first_match(card, ["h1", "p"]).text == "x"
    assert first_match(card, ["h1", "h2"]) is None
    assert first_match(card, []) is None


def test_class_contains_forms() -> None:
    assert class_contains(["productCard-x"], "productCard") is True
    assert class_contains(["other"], "productCard") is False
    assert class_contains(None, "x") is False
    assert class_contains("LINK-btn", "link", case_sensitive=False) is True
    assert class_contains("LINK-btn", "link") is False


@pytest.mark.parametrize(
    ("text", "current", "original", "currency"),
    [
        ("$49.95", "49.95", None, "USD"),
        ("$49.95$29.95", "29.95", "49.95", "USD"),
        ("$49.95 $29.95", "29.95", "49.95", "USD"),
        ("$49.95$49.95", "49.95", None, "USD"),
        ("$20 - $30", "20", None, "USD"),
        ("$30 – $20", "20", None, "USD"),
        ("1,299.00", "1299.00", None, None),
        ("$1,299.00", "1299.00", None, "USD"),
        ("29,99 €", "29.99", None, "EUR"),
        ("€29,99", "29.99", None, "EUR"),
        ("1.299,00 €", "1299.00", "None", "EUR"),
        ("£15.50", "15.50", None, "GBP"),
        ("$14.95$11.21Price After 25% Off", "11.21", "14.95", "USD"),
        ("Sale", None, None, None),
        ("", None, None, None),
    ],
)
def test_parse_price_table(text, current, original, currency) -> None:
    price = parse_price(text)
    assert price.current == (Decimal(current) if current else None)
    assert price.original == (Decimal(original) if original and original != "None" else None)
    assert price.currency == currency
    assert price.raw == text


def test_parse_price_none_input() -> None:
    assert parse_price(None) == Price()
