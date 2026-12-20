"""Per-store run summary: one row per store, a stderr table, JSON output and the exit code."""

import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path

from .models import StoreLink

STATUS_OK = "ok"
STATUS_NO_PARSER = "no-parser"
STATUS_NO_URLS = "no-urls"
STATUS_NO_PRODUCTS = "no-products"
STATUS_ERROR = "error"
STATUS_DISABLED = "disabled"  # store turned off in config; skipped on purpose, never a failure

# Statuses that make the run exit with code 2
FAILING_STATUSES = frozenset({STATUS_NO_URLS, STATUS_NO_PRODUCTS, STATUS_ERROR})

EXIT_OK = 0
EXIT_STORE_FAILED = 2


@dataclass
class ScrapeStats:
    """What the scraping phase saw for one store."""

    urls_scraped: int = 0
    products: int = 0
    cards_dropped: int = 0
    error: str | None = None


@dataclass
class StoreSummary:
    store: str
    strategy: str
    urls_found: int
    urls_scraped: int | None  # None when scraping did not run
    products: int | None
    cards_dropped: int | None
    status: str


def build_summaries(
    store_names: Iterable[str],
    strategies: dict[str, str],
    entries: list[StoreLink],
    scrape_stats: dict[str, ScrapeStats] | None,
    parser_stores: Iterable[str],
    disabled_stores: Iterable[str] = (),
    scraped: bool = True,
) -> list[StoreSummary]:
    """
    One summary per store. scrape_stats is None when scraping did not run
    (discovery only); then only the URL count decides the status.
    """
    found: dict[str, int] = {}
    for e in entries:
        found[e.name] = found.get(e.name, 0) + 1
    parsers = set(parser_stores)
    disabled = set(disabled_stores)
    stats = scrape_stats or {}

    rows: list[StoreSummary] = []
    for name in store_names:
        urls = found.get(name, 0)
        s = stats.get(name)
        if name in disabled:
            status = STATUS_DISABLED
        elif name not in parsers:
            status = STATUS_NO_PARSER
        elif s is not None and s.error:
            status = STATUS_ERROR
        elif urls == 0:
            status = STATUS_NO_URLS
        elif scraped and (s is None or s.products == 0):
            status = STATUS_NO_PRODUCTS
        else:
            status = STATUS_OK
        ran = scraped and name in parsers and name not in disabled
        rows.append(
            StoreSummary(
                store=name,
                strategy=strategies.get(name, "-"),
                urls_found=urls,
                urls_scraped=(s.urls_scraped if s else 0) if ran else None,
                products=(s.products if s else 0) if ran else None,
                cards_dropped=(s.cards_dropped if s else 0) if ran else None,
                status=status,
            )
        )
    return rows


def exit_code_for(summaries: list[StoreSummary]) -> int:
    """0 when every store with a parser is healthy, 2 when one has no URLs, no products or an error."""
    if any(s.status in FAILING_STATUSES for s in summaries):
        return EXIT_STORE_FAILED
    return EXIT_OK


def _cell(value: int | None) -> str:
    return "-" if value is None else str(value)


def format_summary(summaries: list[StoreSummary]) -> str:
    """Plain-text table, one line per store."""
    header = ["Store", "Discovery", "URLs found", "URLs scraped", "Products", "Dropped", "Status"]
    rows = [
        [
            s.store,
            s.strategy,
            _cell(s.urls_found),
            _cell(s.urls_scraped),
            _cell(s.products),
            _cell(s.cards_dropped),
            s.status,
        ]
        for s in summaries
    ]
    widths = [max(len(r[i]) for r in [header, *rows]) for i in range(len(header))]
    lines = ["Run summary:"]
    for r in [header, *rows]:
        lines.append("  " + "  ".join(c.ljust(widths[i]) for i, c in enumerate(r)).rstrip())
    return "\n".join(lines)


def write_summary_json(summaries: list[StoreSummary], path: Path) -> None:
    """Write the same summary as JSON, with the exit code the run will return."""
    payload = {"exit_code": exit_code_for(summaries), "stores": [asdict(s) for s in summaries]}
    Path(path).write_text(json.dumps(payload, indent=2), encoding="utf-8")
