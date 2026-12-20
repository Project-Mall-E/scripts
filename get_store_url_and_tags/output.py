"""Emit results and debug dumps. Keeps I/O and formatting out of pipeline and main."""

import json
import time
from dataclasses import asdict
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from .fixtures import store_slug
from .models import Product, StoreLink
from .utils.logger import get_logger

logger = get_logger(__name__)


def dump_discovered_urls(entries: list[StoreLink], debug_dir: Path) -> None:
    """Write discovered StoreLinks to debug/{store}_urls_{timestamp}.json per store."""
    if not entries:
        return

    debug_dir = Path(debug_dir)
    debug_dir.mkdir(parents=True, exist_ok=True)

    by_store: dict = {}
    for entry in entries:
        if entry.name not in by_store:
            by_store[entry.name] = []
        by_store[entry.name].append(asdict(entry))

    for store_name, store_urls in by_store.items():
        timestamp = int(time.time())
        debug_file = debug_dir / f"{store_slug(store_name)}_urls_{timestamp}.json"
        with open(debug_file, "w") as f:
            json.dump(store_urls, f, indent=2, default=json_default)
        logger.info("Dumped %d URLs for %s to %s", len(store_urls), store_name, debug_file)


def json_default(value: object) -> str:
    """json.dumps fallback for values JSON cannot write.

    Decimal becomes a string, not a float: a string keeps the exact amount
    (24 stays "24", never 24.000000001) and consumers parse it as they need.
    date and datetime become ISO 8601 strings.
    """
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def emit_products(
    products: list[Product],
    *,
    format: str = "text",
) -> None:
    """
    Print products to stdout.
    format: "json" -> JSON array; "text" -> human-readable lines.
    """
    if not products:
        return

    if format == "json":
        print(json.dumps([asdict(p) for p in products], indent=2, default=json_default))
    else:
        print(f"\nFound {len(products)} total products:\n")
        print("-" * 80)
        for p in products:
            print(f"Store: {p.store:<15} | Price: {p.price or '-':<10} | Name: {p.item_name}")
            print(f"Link : {p.item_link}")
            if p.item_image_links:
                print("Images:")
                for u in p.item_image_links:
                    print(f"  {u}")
            else:
                print("Images: (none)")
            if p.item_descriptions:
                print(f"Desc : {p.item_descriptions}")
            print(f"Tags : {p.tags}")
            print("-" * 80)


def emit_discovery_summary(entries: list[StoreLink]) -> None:
    """Log a short summary of discovery results (stores and tag count)."""
    if not entries:
        return
    stores_found = set(e.name for e in entries)
    logger.info("Discovery complete!")
    logger.info("  Total URLs matching criteria: %d", len(entries))
    logger.info("  Stores: %s", ", ".join(sorted(stores_found)))
    all_tags = set()
    for e in entries:
        all_tags.update(e.tags)
    logger.info("  Unique tags: %d", len(all_tags))
