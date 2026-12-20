"""Shared parsing helpers for product cards: selectors, image URLs, prices."""

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from bs4.element import Tag

_CURRENCY_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY"}
_CURRENCY_CODES = ("USD", "EUR", "GBP", "JPY", "CAD", "AUD")

# One amount: optional symbol or code before, digits with , and . separators, optional after.
_AMOUNT_RE = re.compile(
    r"(?P<pre>[$€£¥]|USD|EUR|GBP|JPY|CAD|AUD)?\s*"
    r"(?P<num>\d[\d.,]*\d|\d)"
    r"(?:\s*(?P<post>[$€£¥]|USD|EUR|GBP|JPY|CAD|AUD)(?![\d$€£¥]))?"
)
_RANGE_SEPARATOR_RE = re.compile(r"^\s*(?:-|–|—|to)\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class Price:
    """A parsed price. `original` is the list price when the item is on sale."""

    current: Decimal | None = None
    original: Decimal | None = None
    currency: str | None = None
    raw: str = ""


def class_contains(classes, substring: str, case_sensitive: bool = True) -> bool:
    """Match when any class token contains substring (handles BS4 class as list or str)."""
    if not classes:
        return False
    sub = substring if case_sensitive else substring.lower()
    if isinstance(classes, list):
        return any(
            (sub in (c or "")) if case_sensitive else (sub in (c or "").lower()) for c in classes
        )
    s = classes or ""
    return sub in s if case_sensitive else sub in s.lower()


def first_match(card, selectors: list[str]) -> Tag | None:
    """Return the first element matched by the CSS selectors, tried in order."""
    for selector in selectors:
        element = card.select_one(selector)
        if element is not None:
            return element
    return None


def _to_decimal(num: str) -> Decimal | None:
    """Parse '1,299.00', '29,99' or '1.299,00' into a Decimal."""
    decimal_sep: str | None
    has_dot, has_comma = "." in num, "," in num
    if has_dot and has_comma:
        decimal_sep = "." if num.rfind(".") > num.rfind(",") else ","
    elif has_comma:
        tail = num.rsplit(",", 1)[1]
        decimal_sep = "," if num.count(",") == 1 and len(tail) != 3 else None
    elif has_dot:
        decimal_sep = "." if num.count(".") == 1 else None
    else:
        decimal_sep = None
    if decimal_sep is None:
        cleaned = num.replace(",", "").replace(".", "")
    else:
        whole, frac = num.rsplit(decimal_sep, 1)
        cleaned = whole.replace(",", "").replace(".", "") + "." + frac
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def _currency_of(match: re.Match) -> str | None:
    marker = match.group("pre") or match.group("post")
    if not marker:
        return None
    return _CURRENCY_SYMBOLS.get(marker, marker if marker in _CURRENCY_CODES else None)


def parse_price(text: str | None) -> Price:
    """Parse card price text into current, original and currency.

    '$49.95' -> current 49.95. '$49.95$29.95' is list then sale price. '$20 - $30' is a
    range: the lower amount is the current price. When the text has currency marks, bare
    numbers (such as '25% off') are ignored.
    """
    raw = text or ""
    matches = list(_AMOUNT_RE.finditer(raw))
    marked = [m for m in matches if m.group("pre") or m.group("post")]
    matches = marked or matches

    amounts: list[Decimal] = []
    currency: str | None = None
    previous: re.Match | None = None
    for match in matches:
        value = _to_decimal(match.group("num"))
        if value is None:
            continue
        currency = currency or _currency_of(match)
        is_range_end = (
            previous is not None
            and _RANGE_SEPARATOR_RE.match(raw[previous.end() : match.start()]) is not None
        )
        if is_range_end and amounts:
            amounts[-1] = min(amounts[-1], value)
        else:
            amounts.append(value)
        previous = match

    if not amounts:
        return Price(raw=raw)
    if len(amounts) == 1:
        return Price(current=amounts[0], currency=currency, raw=raw)
    first, last = amounts[0], amounts[-1]
    if first > last:
        return Price(current=last, original=first, currency=currency, raw=raw)
    return Price(current=first, currency=currency, raw=raw)
