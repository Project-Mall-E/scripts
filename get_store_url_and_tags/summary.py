"""Per-store run summary: one row per store, a stderr table, JSON output and the exit code."""

import json
import subprocess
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
    products_with_sizes: int = 0
    cards_dropped: int = 0
    refused_products: int = 0  # not saved: the link is not https on the store's host
    refused_photos: int = 0  # photo links removed because they are not https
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
    saved: int = 0  # products storage accepted
    save_failed: int = 0  # products storage did not accept, also after the last retry
    distinct_links: int = 0  # product links, without fragment and trailing slash
    distinct_links_no_query: int = 0  # the same links without their query part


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
    saved: int | None = None  # None when the run does not store products
    save_failed: int | None = None
    refused_products: int | None = None
    refused_photos: int | None = None
    distinct_links: int | None = None
    distinct_links_no_query: int | None = None
    products_with_sizes: int | None = None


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
    storing: bool = False,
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
                products_with_sizes=(s.products_with_sizes if s else 0) if ran else None,
                refused_products=(s.refused_products if s else 0) if ran else None,
                refused_photos=(s.refused_photos if s else 0) if ran else None,
                status=status,
                pages_fetched=(s.pages_fetched if s else 0) if ran else None,
                pages_skipped=(s.pages_skipped if s else 0) if ran else None,
                discovery_pages=(discovery_pages or {}).get(name, 0)
                if name not in disabled
                else None,
                blocks=(s.blocks if s else 0) if ran else None,
                suspected_blocks=(s.suspected_blocks if s else 0) if ran else None,
                stopped_reason=(s.stopped_reason if s else None)
                or (stopped_reasons or {}).get(name),
                slowed_delay=s.slowed_delay if s else None,
                from_cache=name in cached,
                saved=(s.saved if s else 0) if ran and storing else None,
                save_failed=(s.save_failed if s else 0) if ran and storing else None,
                distinct_links=(s.distinct_links if s else 0) if ran else None,
                distinct_links_no_query=(s.distinct_links_no_query if s else 0) if ran else None,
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
    header = [
        "Store",
        "Discovery",
        "Cached",
        "URLs found",
        "URLs scraped",
        "Products",
        "With sizes",
        "Saved",
        "Save failed",
        "Dropped",
        "Refused products",
        "Refused photos",
        "Disc. pages",
        "Pages",
        "Skipped",
        "Blocks",
        "Suspect",
        "Status",
    ]
    rows = [
        [
            s.store,
            s.strategy,
            "yes" if s.from_cache else "no",
            _cell(s.urls_found),
            _cell(s.urls_scraped),
            _cell(s.products),
            _cell(s.products_with_sizes),
            _cell(s.saved),
            _cell(s.save_failed),
            _cell(s.cards_dropped),
            _cell(s.refused_products),
            _cell(s.refused_photos),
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
            lines.append(
                f"  {s.store} slowed after a block: final delay {s.slowed_delay[0]:.0f}-{s.slowed_delay[1]:.0f}s"
            )
    return "\n".join(lines)


def git_commit(code_dir: Path | None = None) -> str | None:
    """The commit of the code in code_dir; None when git cannot tell.

    A copy installed inside some other checkout is not tracked there, so it gives None and
    not that checkout's commit."""

    code_dir = code_dir or Path(__file__).resolve().parent

    def git(*args: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(code_dir), *args],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        return done.stdout.strip()

    try:
        git("ls-files", "--error-unmatch", "summary.py")
        return git("rev-parse", "HEAD") or None
    except (OSError, subprocess.SubprocessError):
        return None


def write_summary_json(summaries: list[StoreSummary], path: Path, run: dict | None = None) -> None:
    """Write the same summary as JSON, with the exit code the run will return.

    ``run`` says what made the numbers: commit, start and end time, command options."""
    payload = {"exit_code": exit_code_for(summaries), "stores": [asdict(s) for s in summaries]}
    if run is not None:
        payload["run"] = run
    Path(path).write_text(json.dumps(payload, indent=2), encoding="utf-8")
