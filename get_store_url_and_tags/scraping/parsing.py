"""Shared parsing helpers for product cards: selectors, image URLs, prices."""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from bs4.element import Tag

from ..utils.urls import abs_url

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


def _srcset_urls(value: str) -> list[str]:
    """URLs from a srcset value: 'a.jpg 1x, b.jpg 2x' -> ['a.jpg', 'b.jpg']."""
    urls = []
    for candidate in value.split(","):
        parts = candidate.split()
        if parts:
            urls.append(parts[0])
    return urls


def collect_image_urls(
    card,
    base_url: str,
    attrs: Iterable[str] = ("src", "data-src", "srcset"),
    keep: Callable[[str], bool] | None = None,
) -> list[str]:
    """Absolute image URLs from the card's <img> tags, in DOM order, without duplicates.

    Drops empty values and `data:` placeholders. `keep` is an optional store rule: a URL is
    returned only when keep(url) is true.
    """
    urls: list[str] = []
    for img in card.find_all("img"):
        for attr in attrs:
            raw_value = img.get(attr)
            if not raw_value or not isinstance(raw_value, str):
                continue
            candidates = _srcset_urls(raw_value) if attr == "srcset" else [raw_value]
            for candidate in candidates:
                url = abs_url(candidate, base_url)
                if url and (keep is None or keep(url)):
                    urls.append(url)
    return list(dict.fromkeys(urls))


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
