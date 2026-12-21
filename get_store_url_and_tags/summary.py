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
STATUS_BLOCKED = "blocked"  # the crawl guard stopped the store because of a block
STATUS_DISABLED = "disabled"  # store turned off in config; skipped on purpose, never a failure

# Statuses that make the run exit with code 2
FAILING_STATUSES = frozenset({STATUS_NO_URLS, STATUS_NO_PRODUCTS, STATUS_ERROR, STATUS_BLOCKED})

EXIT_OK = 0
EXIT_STORE_FAILED = 2


@dataclass
class ScrapeStats:
    """What the scraping phase saw for one store."""

    urls_scraped: int = 0
    products: int = 0
    cards_dropped: int = 0
    error: str | None = None
    pages_fetched: int = 0  # page loads the crawl guard allowed
    pages_skipped: int = 0  # pages not fetched because they were fetched recently
    blocks: int = 0  # HTTP 403/429 or bot-check pages met
    suspected_blocks: int = 0  # small pages with 0 products (may be a block page)
    stopped_reason: str | None = None  # why the store stopped early (block or budget)
    blocked: bool = False  # the stop was a block
    slowed_delay: tuple[float, float] | None = None  # delay range after a block slowed the store
    pdp_fetched: int = 0  # product pages read by --enrich-pdp
    pdp_failed: int = 0  # product pages that failed; tried again on a later run
    gallery_checked: int = 0  # products whose gallery views were looked up (--gallery)
    gallery_images: int = 0  # gallery views saved
    gallery_failed: int = 0  # products whose gallery lookup failed; tried again on a later run


@dataclass
class StoreSummary:
    store: str
    strategy: str
    urls_found: int
    urls_scraped: int | None  # None when scraping did not run
    products: int | None
    cards_dropped: int | None
    status: str
    pages_fetched: int | None = None
    pages_skipped: int | None = None
    discovery_pages: int | None = None
    blocks: int | None = None
    suspected_blocks: int | None = None
    stopped_reason: str | None = None
    slowed_delay: tuple[float, float] | None = None
    from_cache: bool = False  # the URLs came from the saved list, not from a discovery


def build_summaries(
    store_names: Iterable[str],
    strategies: dict[str, str],
    entries: list[StoreLink],
    scrape_stats: dict[str, ScrapeStats] | None,
    parser_stores: Iterable[str],
    disabled_stores: Iterable[str] = (),
    scraped: bool = True,
    discovery_pages: dict[str, int] | None = None,
    stopped_reasons: dict[str, str] | None = None,
    cached_stores: Iterable[str] = (),
    blocked_stores: Iterable[str] = (),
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
    cached = set(cached_stores)
    blocked = set(blocked_stores)

    rows: list[StoreSummary] = []
    for name in store_names:
        urls = found.get(name, 0)
        s = stats.get(name)
        if name in disabled:
            status = STATUS_DISABLED
        elif s is not None and s.error:
            status = STATUS_ERROR
        elif name in blocked or (s is not None and s.blocked):
            status = STATUS_BLOCKED
        elif name not in parsers:
            status = STATUS_NO_PARSER
        elif urls == 0:
            status = STATUS_NO_URLS
        elif scraped and (s is None or s.products == 0):
            status = STATUS_NO_PRODUCTS
        else:
            status = STATUS_OK
        # a store without a parser still ran when the fallback loaded pages
        ran = scraped and name not in disabled and (name in parsers or s is not None)
        rows.append(
            StoreSummary(
                store=name,
                strategy=strategies.get(name, "-"),
                urls_found=urls,
                urls_scraped=(s.urls_scraped if s else 0) if ran else None,
                products=(s.products if s else 0) if ran else None,
                cards_dropped=(s.cards_dropped if s else 0) if ran else None,
                status=status,
                pages_fetched=(s.pages_fetched if s else 0) if ran else None,
                pages_skipped=(s.pages_skipped if s else 0) if ran else None,
                discovery_pages=(discovery_pages or {}).get(name, 0) if name not in disabled else None,
                blocks=(s.blocks if s else 0) if ran else None,
                suspected_blocks=(s.suspected_blocks if s else 0) if ran else None,
                stopped_reason=(s.stopped_reason if s else None) or (stopped_reasons or {}).get(name),
                slowed_delay=s.slowed_delay if s else None,
                from_cache=name in cached,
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
    header = ["Store", "Discovery", "Cached", "URLs found", "URLs scraped", "Products", "Dropped", "Disc. pages", "Pages", "Skipped", "Blocks", "Suspect", "Status"]
    rows = [
        [
            s.store,
            s.strategy,
            "yes" if s.from_cache else "no",
            _cell(s.urls_found),
            _cell(s.urls_scraped),
            _cell(s.products),
            _cell(s.cards_dropped),
            _cell(s.discovery_pages),
            _cell(s.pages_fetched),
            _cell(s.pages_skipped),
            _cell(s.blocks),
            _cell(s.suspected_blocks),
            s.status,
        ]
        for s in summaries
    ]
    widths = [max(len(r[i]) for r in [header, *rows]) for i in range(len(header))]
    lines = ["Run summary:"]
    for r in [header, *rows]:
        lines.append("  " + "  ".join(c.ljust(widths[i]) for i, c in enumerate(r)).rstrip())
    for s in summaries:
        if s.stopped_reason:
            lines.append(f"  {s.store} stopped early: {s.stopped_reason}")
    for s in summaries:
        if s.slowed_delay:
            lines.append(f"  {s.store} slowed after a block: final delay {s.slowed_delay[0]:.0f}-{s.slowed_delay[1]:.0f}s")
    return "\n".join(lines)


def write_summary_json(summaries: list[StoreSummary], path: Path) -> None:
    """Write the same summary as JSON, with the exit code the run will return."""
    payload = {"exit_code": exit_code_for(summaries), "stores": [asdict(s) for s in summaries]}
    Path(path).write_text(json.dumps(payload, indent=2), encoding="utf-8")
