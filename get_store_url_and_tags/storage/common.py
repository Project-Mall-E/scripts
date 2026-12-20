"""Shared helpers for storage providers."""

from dataclasses import asdict, is_dataclass
from decimal import Decimal
from typing import Any


def item_to_dict(item: Any) -> dict[str, Any]:
    """Convert a Product-like item to a plain dict for persistence.

    Decimal values become floats so the dict is JSON and Firestore safe.
    """
    if is_dataclass(item) and not isinstance(item, type):
        data = asdict(item)
    elif isinstance(item, dict):
        data = dict(item)
    else:
        raise TypeError("item must be a dataclass instance or dict")
    return {k: float(v) if isinstance(v, Decimal) else v for k, v in data.items()}
