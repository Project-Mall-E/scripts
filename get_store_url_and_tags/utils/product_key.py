"""Stores whose product address holds the menu path, so one product has several addresses.

For these stores a part of the address names the product, and that part is its identity: a run
merges the addresses that share it, and a save keeps the address that is already stored (it is the
key of the row, and favorites and lists hold it).
"""

import re

_KEY_IN_LINK = {
    # .../p/<menu path>/<name>/<style>_<style>_<colour>
    "AmericanEagle": re.compile(
        r"^https?://(?:www\.)?ae\.com/(?:[^?#]*/)?p/(?:[^?#]*/)?(\d+_\d+_\d+)/?(?:[?#]|$)"
    ),
}


def product_key(store: str, link: str | None) -> str | None:
    """The part of `link` that names the product, or None when the address itself is the identity."""
    pattern = _KEY_IN_LINK.get(store)
    match = pattern.match((link or "").strip()) if pattern else None
    return match.group(1) if match else None


def store_of_keyed_link(link: str) -> str | None:
    """The store whose product key `link` holds, for callers that have only the address."""
    return next((store for store in _KEY_IN_LINK if product_key(store, link)), None)
