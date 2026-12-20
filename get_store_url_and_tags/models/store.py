"""Store configuration model."""

from dataclasses import dataclass, field


@dataclass
class StoreDefinition:
    """
    Configuration for a store to crawl (from config/stores.json).
    name must match a scraper STORE_NAME in scraping/scrapers/ to scrape products.
    """

    name: str  # display name; must match scraper STORE_NAME for product scraping
    homepage: str  # start URL for discovery
    domain: str  # e.g. ae.com; used for robots.txt
    discovery_strategy: str = "auto"  # auto | sitemap | navigation | links
    extra_category_patterns: list[str] = field(
        default_factory=list
    )  # regex; URLs matching are kept
    extra_exclude_patterns: list[str] = field(
        default_factory=list
    )  # regex; URLs matching are dropped
    max_path_depth: int | None = None  # max path segments (e.g. 3 = /a/b/c)
    sitemap_urls: list[str] = field(
        default_factory=list
    )  # explicit sitemap or sitemap-index URLs, tried before the common paths
    seed_urls: list[str] = field(
        default_factory=list
    )  # known category URLs, used when every strategy finds nothing
    disabled_reason: str | None = None  # when set, the store is skipped with one log line
