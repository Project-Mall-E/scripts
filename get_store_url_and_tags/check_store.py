"""check-store: one command that shows whether a store works end to end.

Runs discovery for one store, scrapes one category page, prints what was found, and can save
the page as an HTML fixture for the parser tests.
"""

import sys
from dataclasses import dataclass, field, replace
from pathlib import Path

from .app import PipelineOptions, PipelineResult, run_pipeline
from .config import Config
from .fixtures import clean_html_for_fixture, fixture_file_name, store_slug, write_text_safely
from .models import Product, StoreLink

SAMPLE_URLS = 5
SAMPLE_PRODUCTS = 3
FIXTURES_DIR = Path(__file__).resolve().parent / "tests" / "fixtures"

# Product fields reported with the share of products that lack them.
FIELD_CHECKS = {
    "name": lambda p: bool((p.item_name or "").strip()),
    "price": lambda p: bool((p.price or "").strip()),
    "link": lambda p: bool((p.item_link or "").strip()),
    "images": lambda p: bool(p.item_image_links),
    "descriptions": lambda p: bool(p.item_descriptions),
    "tags": lambda p: bool(p.tags),
    "price_amount": lambda p: p.price_amount is not None,
}


@dataclass
class CheckResult:
    """Everything check-store found for one store."""

    store: str
    strategy: str = "-"
    status: str = "-"
    urls: list[StoreLink] = field(default_factory=list)
    scraped_url: str | None = None
    products: list[Product] = field(default_factory=list)
    cards_dropped: int | None = None
    fixture_path: Path | None = None
    fixture_error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def missing_field_shares(products: list[Product]) -> dict[str, float]:
    """Share (0.0 to 1.0) of products missing each field. Empty when there are no products."""
    if not products:
        return {}
    return {
        name: sum(1 for p in products if not has(p)) / len(products)
        for name, has in FIELD_CHECKS.items()
    }


def resolve_store_name(config: Config, name: str) -> str:
    """The configured store name that matches `name` ignoring case. Raises ValueError if none."""
    for store in config.stores:
        if store.name.lower() == name.lower():
            return store.name
    known = ", ".join(sorted(s.name for s in config.stores))
    raise ValueError(f"Unknown store {name!r}. Configured stores: {known}")


def format_check(result: CheckResult) -> str:
    """Plain-text report for one store."""
    lines = [
        f"Store:     {result.store}",
        f"Status:    {result.status}",
        f"Strategy:  {result.strategy}",
        f"URLs:      {len(result.urls)}",
    ]
    for link in result.urls[:SAMPLE_URLS]:
        lines.append(f"  {link.url}  [{' / '.join(link.tags)}]")
    lines.append(f"Scraped:   {result.scraped_url or '(no page scraped)'}")
    lines.append(f"Products:  {len(result.products)}")
    if result.cards_dropped:
        lines.append(f"Dropped:   {result.cards_dropped} incomplete cards")
    shares = missing_field_shares(result.products)
    if shares:
        lines.append(f"With sizes: {sum(1 for p in result.products if p.sizes)}")
        lines.append("Missing fields:")
        lines.extend(f"  {name:<13}{share:>4.0%}" for name, share in shares.items())
        lines.append("Sample products:")
        for p in result.products[:SAMPLE_PRODUCTS]:
            lines.append(f"  {p.item_name} | {p.price} | {p.item_link}")
    if result.fixture_path:
        lines.append(f"Fixture:   saved to {result.fixture_path}")
    if result.fixture_error:
        lines.append(f"Fixture:   not saved ({result.fixture_error})")
    return "\n".join(lines)


def result_from_pipeline(store: str, pipeline: PipelineResult) -> CheckResult:
    """Fold a pipeline result for one store into a CheckResult."""
    summary = next((s for s in pipeline.summaries if s.store == store), None)
    entries = [e for e in pipeline.entries if e.name == store]
    return CheckResult(
        store=store,
        strategy=summary.strategy if summary else "-",
        status=summary.status if summary else "-",
        urls=entries,
        scraped_url=entries[0].url if entries and pipeline.products is not None else None,
        products=list(pipeline.products or []),
        cards_dropped=summary.cards_dropped if summary else None,
    )


def _print_progress(line: str) -> None:
    """To stderr, so stdout holds only the report. check-store hides INFO logs by default."""
    print(f"check-store: {line}", file=sys.stderr, flush=True)


async def check_store(
    config: Config,
    name: str,
    *,
    save_fixture: bool = False,
    headless: bool = True,
    fixtures_dir: Path = FIXTURES_DIR,
    debug_dir: Path | None = None,
    dump_item_html: bool = False,
    dump_urls: bool = False,
) -> CheckResult:
    """Run discovery for the store, scrape its first category page, optionally save a fixture."""
    store = resolve_store_name(config, name)
    # The random start wait spreads a run of many stores; with one store it only looks like a hang.
    config = replace(config, settings=replace(config.settings, store_start_jitter_seconds=0.0))
    pages: list[tuple[str, str]] = []
    options = PipelineOptions(
        stores_filter=[store],
        headless=headless,
        max_urls_per_shop=1,
        dump_item_html=dump_item_html,
        dump_urls=dump_urls,
        debug_dir=debug_dir,
        html_sink=lambda url, html: pages.append((url, html)),
        progress=lambda line: _print_progress(f"{line} for {store}"),
    )
    result = result_from_pipeline(store, await run_pipeline(config, options))
    if pages:  # the run orders the URLs by last read, so it need not be the first one found
        result.scraped_url = pages[0][0]
    if save_fixture:
        if not pages:
            result.fixture_error = "no page was scraped"
        else:
            url, html = pages[0]
            path = fixtures_dir / store_slug(store) / fixture_file_name(url)
            if write_text_safely(path, clean_html_for_fixture(html)) is None:
                result.fixture_error = f"could not write {path}"
            else:
                result.fixture_path = path
    return result
