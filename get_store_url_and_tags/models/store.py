"""Store configuration model."""

from dataclasses import dataclass, field

from ..utils.urls import same_site

DEFAULT_MAX_PAGES = 5  # pages (or "load more" steps) read per category when a store sets none


@dataclass
class StoreDefinition:
    """
    Configuration for a store to crawl (from config/stores.json).
    name must match a scraper STORE_NAME in scraping/scrapers/ to scrape products.
    """

    name: str  # display name; must match scraper STORE_NAME for product scraping
    homepage: str  # start URL for discovery
    domain: str  # e.g. ae.com; used for robots.txt
    discovery_strategy: str = "auto"  # auto | sitemap | navigation | links | seed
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
    category_allow_list: list[str] = field(
        default_factory=list
    )  # when set, only these discovered category URLs are read
    extra_domains: list[str] = field(
        default_factory=list
    )  # other hosts the store legitimately uses (e.g. a redirect domain)
    parser: str | None = (
        None  # "structured" = read JSON-LD only; None = registered parser, else JSON-LD fallback
    )
    default_gender: str | None = None  # for a product whose pages and name give no gender
    max_pages: int = DEFAULT_MAX_PAGES  # pages / load-more steps read per category
    link_crawler_max_pages: int = 15  # pages the link crawler loads for this store per run
    daily_page_budget: int | None = None  # page loads per day for this store; None = global default
    crawl_delay_min_seconds: float | None = None  # None = settings value
    crawl_delay_max_seconds: float | None = None  # None = settings value
    block_backoff_seconds: tuple[float, ...] | None = None  # None = settings value
    disabled_reason: str | None = None  # when set, the store is skipped with one log line
    gallery: dict | None = None  # image-server gallery (see scraping/scene7.py); None = none
    headless: bool | None = None  # False = this store needs a headed browser (Xvfb if no display)
    robots_read_by_hand: bool = (
        False  # True = the owner read the rules by hand; a 401/403 on robots.txt does not block
    )
    keep_session: bool = False  # True = reuse this store's saved cookies between pages and runs (owner approval needed)
    proxy_env: str | None = (
        None  # NAME of an env var holding the proxy URL(s); never the URL itself
    )

    def is_own_site(self, url: str) -> bool:
        """True when url is on the store's domain, a subdomain, or an extra domain."""
        return any(same_site(url, d) for d in (self.domain, *self.extra_domains))
