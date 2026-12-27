"""Configuration loading. Depends only on models."""

import json
from dataclasses import dataclass
from pathlib import Path

from ..models import StoreDefinition
from ..models.store import DEFAULT_MAX_PAGES

DEFAULT_USER_AGENT = ""  # empty = the browser's own user agent (HeadlessChrome token replaced)


@dataclass
class Settings:
    """Global settings for the discovery system (from config JSON "settings" block)."""

    rate_limit_seconds: float = 1.2  # delay between requests per domain (polite crawler default)
    rate_limit_jitter: float = 0.0  # optional ± seconds added to rate limit (e.g. 0.2 for ±0.2s)
    max_retries: int = 3
    request_timeout_seconds: float = 30.0
    # Identity. robots_agent is the product token matched against robots.txt rules;
    # user_agent is the full string the browser sends. See README "Identity and robots.txt".
    robots_agent: str = "ClothingAggregatorBot"
    user_agent: str = DEFAULT_USER_AGENT
    # None = Playwright's bundled Chromium; "chrome" = the installed Google Chrome.
    browser_channel: str | None = None
    # Which identity plain HTTP requests (robots.txt, sitemaps) send: "robots_agent" or "user_agent".
    http_identity: str = "robots_agent"
    max_crawl_depth: int = 2  # link crawler max depth
    # Polite crawling (see utils/crawl_guard.py)
    crawl_delay_min_seconds: float = 2.0  # random wait between two page loads on one store
    crawl_delay_max_seconds: float = 5.0
    suspect_block_bytes: int = (
        20000  # a page under this size with 0 products counts as a suspected block
    )
    daily_page_budget: int = 500  # page loads per store per day; a store may set its own
    pdp_refresh_days: float = 30.0  # --enrich-pdp reads a product page again after this many days
    discovery_cache_days: float = (
        7.0  # reuse a store's saved URL list this long; 0 = always discover
    )
    store_start_jitter_seconds: float = (
        120.0  # each store waits a random 0 to this many seconds before it starts (parallel runs)
    )
    max_concurrent_stores: int = 3  # stores discovered or scraped at the same time (parallel runs)
    recent_page_days: float = (
        7.0  # a product page fetched within this many days is not fetched again
    )
    image_delay_min_seconds: float = (
        0.5  # image servers (e.g. Scene7) have their own, lighter limit
    )
    image_delay_max_seconds: float = 1.5
    block_backoff_seconds: tuple[float, ...] = (
        30.0,
        120.0,
    )  # waits after a block, then the store stops
    block_delay_factor: float = (
        4.0  # after a block, multiply the store's delay range by this for the rest of the run
    )
    max_block_delay_seconds: float = 300.0  # the raised delay never goes above this
    block_rest_hours: float = (
        24.0  # a store that blocked us rests this long before the next run tries it
    )
    max_block_rest_days: float = 7.0  # each block in a row doubles the rest, up to this
    max_blocks_per_run: int = 3  # blocks on one store in one run (all URLs) before the store stops
    # Scraping (product listing pages)
    scrape_page_wait_seconds: float = 2.5  # wait after page load before scraping
    scrape_scroll_delay_seconds: float = 0.6  # delay between scroll steps
    scrape_scroll_count: int = 2  # number of scroll steps to mimic human behavior
    fallback_probe_pages: int = (
        2  # a store with no parser stops after this many URLs in a row with 0 products (0 = never)
    )
    save_every_category_urls: int = (
        10  # with --store-in-database: save a store's products this often
    )
    # Navigation discovery
    navigation_wait_seconds: float = 1.5  # wait after goto before extracting nav
    navigation_hover_delay_seconds: float = 0.2  # delay per hover
    navigation_post_hover_seconds: float = 0.5  # delay after hover block before extracting links
    # Link crawler
    link_crawler_post_goto_seconds: float = (
        0.5  # wait after each page.goto (rate_limiter handles main delay)
    )

    @property
    def http_agent(self) -> str:
        """User-Agent for plain HTTP requests (robots.txt, sitemaps), chosen by `http_identity`."""
        if self.http_identity not in ("robots_agent", "user_agent"):
            raise ValueError(
                f"settings.http_identity must be 'robots_agent' or 'user_agent', got {self.http_identity!r}"
            )
        # An empty user_agent means "the browser's own", which plain HTTP has none of.
        return getattr(self, self.http_identity) or self.robots_agent


@dataclass
class Config:
    """Configuration container: list of stores + global settings. See README §2."""

    stores: list[StoreDefinition]
    settings: Settings

    @property
    def robots_read_by_hand(self) -> list[str]:
        """Domains of the stores whose robots.txt rules the owner read by hand."""
        return [
            d for s in self.stores if s.robots_read_by_hand for d in (s.domain, *s.extra_domains)
        ]


def load_config(config_path: str | None = None) -> Config:
    """
    Load configuration from JSON file.

    Args:
        config_path: Path to config file, or None to use default

    Returns:
        Loaded Config object
    """
    if config_path is None:
        config_path = Path(__file__).parent / "stores.json"
    else:
        config_path = Path(config_path)

    with open(config_path) as f:
        data = json.load(f)

    stores = [
        StoreDefinition(
            name=s["name"],
            homepage=s["homepage"],
            domain=s["domain"],
            discovery_strategy=s.get("discovery_strategy", "auto"),
            extra_category_patterns=s.get("extra_category_patterns", []),
            extra_exclude_patterns=s.get("extra_exclude_patterns", []),
            max_path_depth=s.get("max_path_depth", None),
            sitemap_urls=s.get("sitemap_urls", []),
            seed_urls=s.get("seed_urls", []),
            category_allow_list=s.get("category_allow_list", []),
            extra_domains=s.get("extra_domains", []),
            parser=s.get("parser"),
            default_gender=s.get("default_gender"),
            max_pages=s.get("max_pages", DEFAULT_MAX_PAGES),
            link_crawler_max_pages=s.get("link_crawler_max_pages", 15),
            daily_page_budget=s.get("daily_page_budget"),
            crawl_delay_min_seconds=s.get("crawl_delay_min_seconds"),
            crawl_delay_max_seconds=s.get("crawl_delay_max_seconds"),
            block_backoff_seconds=(
                tuple(s["block_backoff_seconds"]) if s.get("block_backoff_seconds") else None
            ),
            disabled_reason=s.get("disabled_reason"),
            gallery=s.get("gallery"),
            headless=s.get("headless"),
            proxy_env=s.get("proxy_env"),
            keep_session=bool(s.get("keep_session", False)),
            # only a real JSON true lifts the block
            robots_read_by_hand=s.get("robots_read_by_hand") is True,
        )
        for s in data.get("stores", [])
    ]

    settings_data = data.get("settings", {})
    settings = Settings(
        rate_limit_seconds=settings_data.get("rate_limit_seconds", 1.2),
        rate_limit_jitter=settings_data.get("rate_limit_jitter", 0.0),
        max_retries=settings_data.get("max_retries", 3),
        request_timeout_seconds=settings_data.get("request_timeout_seconds", 30.0),
        robots_agent=settings_data.get("robots_agent", "ClothingAggregatorBot"),
        user_agent=settings_data.get("user_agent", DEFAULT_USER_AGENT),
        browser_channel=settings_data.get("browser_channel"),
        http_identity=settings_data.get("http_identity", "robots_agent"),
        max_crawl_depth=settings_data.get("max_crawl_depth", 2),
        crawl_delay_min_seconds=settings_data.get("crawl_delay_min_seconds", 2.0),
        crawl_delay_max_seconds=settings_data.get("crawl_delay_max_seconds", 5.0),
        suspect_block_bytes=settings_data.get("suspect_block_bytes", 20000),
        daily_page_budget=settings_data.get("daily_page_budget", 500),
        pdp_refresh_days=settings_data.get("pdp_refresh_days", 30.0),
        discovery_cache_days=settings_data.get("discovery_cache_days", 7.0),
        store_start_jitter_seconds=settings_data.get("store_start_jitter_seconds", 120.0),
        max_concurrent_stores=settings_data.get("max_concurrent_stores", 3),
        recent_page_days=settings_data.get("recent_page_days", 7.0),
        image_delay_min_seconds=settings_data.get("image_delay_min_seconds", 0.5),
        image_delay_max_seconds=settings_data.get("image_delay_max_seconds", 1.5),
        block_backoff_seconds=tuple(settings_data.get("block_backoff_seconds", (30.0, 120.0))),
        max_blocks_per_run=settings_data.get("max_blocks_per_run", 3),
        block_delay_factor=settings_data.get("block_delay_factor", 4.0),
        max_block_delay_seconds=settings_data.get("max_block_delay_seconds", 300.0),
        block_rest_hours=settings_data.get("block_rest_hours", 24.0),
        max_block_rest_days=settings_data.get("max_block_rest_days", 7.0),
        scrape_page_wait_seconds=settings_data.get("scrape_page_wait_seconds", 2.5),
        scrape_scroll_delay_seconds=settings_data.get("scrape_scroll_delay_seconds", 0.6),
        scrape_scroll_count=settings_data.get("scrape_scroll_count", 2),
        fallback_probe_pages=settings_data.get("fallback_probe_pages", 2),
        save_every_category_urls=settings_data.get("save_every_category_urls", 10),
        navigation_wait_seconds=settings_data.get("navigation_wait_seconds", 1.5),
        navigation_hover_delay_seconds=settings_data.get("navigation_hover_delay_seconds", 0.2),
        navigation_post_hover_seconds=settings_data.get("navigation_post_hover_seconds", 0.5),
        link_crawler_post_goto_seconds=settings_data.get("link_crawler_post_goto_seconds", 0.5),
    )

    _check_store_pacing(stores, settings)
    if settings.max_concurrent_stores < 1:
        raise ValueError("max_concurrent_stores must be at least 1")
    if settings.save_every_category_urls < 1:
        raise ValueError("save_every_category_urls must be at least 1")
    if settings.store_start_jitter_seconds < 0:
        raise ValueError("store_start_jitter_seconds must not be negative")
    return Config(stores=stores, settings=settings)


def _check_store_pacing(stores: list[StoreDefinition], settings: "Settings") -> None:
    """Reject a store whose effective delay range is backwards (min larger than max)."""
    for s in stores:
        low = (
            s.crawl_delay_min_seconds
            if s.crawl_delay_min_seconds is not None
            else settings.crawl_delay_min_seconds
        )
        high = (
            s.crawl_delay_max_seconds
            if s.crawl_delay_max_seconds is not None
            else settings.crawl_delay_max_seconds
        )
        if low > high:
            raise ValueError(
                f"Store {s.name!r}: crawl_delay_min_seconds ({low}) is larger than "
                f"crawl_delay_max_seconds ({high})"
            )


def save_config(config: Config, config_path: str) -> None:
    """
    Save configuration to JSON file.

    Args:
        config: Config object to save
        config_path: Path to save to
    """
    data = {
        "stores": [
            {
                "name": s.name,
                "homepage": s.homepage,
                "domain": s.domain,
                "discovery_strategy": s.discovery_strategy,
                "extra_category_patterns": s.extra_category_patterns,
                "extra_exclude_patterns": s.extra_exclude_patterns,
                "max_path_depth": s.max_path_depth,
                "max_pages": s.max_pages,
                **(
                    {"link_crawler_max_pages": s.link_crawler_max_pages}
                    if s.link_crawler_max_pages != 15
                    else {}
                ),
                **({"daily_page_budget": s.daily_page_budget} if s.daily_page_budget else {}),
                **({"category_allow_list": s.category_allow_list} if s.category_allow_list else {}),
                **({"gallery": s.gallery} if s.gallery else {}),
                **({"headless": s.headless} if s.headless is not None else {}),
                **({"proxy_env": s.proxy_env} if s.proxy_env else {}),
                **({"keep_session": True} if s.keep_session else {}),
                **({"robots_read_by_hand": True} if s.robots_read_by_hand else {}),
                **{
                    k: list(v) if isinstance(v, tuple) else v
                    for k in (
                        "crawl_delay_min_seconds",
                        "crawl_delay_max_seconds",
                        "block_backoff_seconds",
                    )
                    if (v := getattr(s, k)) is not None
                },
            }
            for s in config.stores
        ],
        "settings": {
            "rate_limit_seconds": config.settings.rate_limit_seconds,
            "rate_limit_jitter": config.settings.rate_limit_jitter,
            "max_retries": config.settings.max_retries,
            "request_timeout_seconds": config.settings.request_timeout_seconds,
            "robots_agent": config.settings.robots_agent,
            "user_agent": config.settings.user_agent,
            "browser_channel": config.settings.browser_channel,
            "http_identity": config.settings.http_identity,
            "max_crawl_depth": config.settings.max_crawl_depth,
            "crawl_delay_min_seconds": config.settings.crawl_delay_min_seconds,
            "crawl_delay_max_seconds": config.settings.crawl_delay_max_seconds,
            "suspect_block_bytes": config.settings.suspect_block_bytes,
            "daily_page_budget": config.settings.daily_page_budget,
            "pdp_refresh_days": config.settings.pdp_refresh_days,
            "discovery_cache_days": config.settings.discovery_cache_days,
            "store_start_jitter_seconds": config.settings.store_start_jitter_seconds,
            "max_concurrent_stores": config.settings.max_concurrent_stores,
            "recent_page_days": config.settings.recent_page_days,
            "image_delay_min_seconds": config.settings.image_delay_min_seconds,
            "image_delay_max_seconds": config.settings.image_delay_max_seconds,
            "block_backoff_seconds": list(config.settings.block_backoff_seconds),
            "max_blocks_per_run": config.settings.max_blocks_per_run,
            "block_delay_factor": config.settings.block_delay_factor,
            "max_block_delay_seconds": config.settings.max_block_delay_seconds,
            "block_rest_hours": config.settings.block_rest_hours,
            "max_block_rest_days": config.settings.max_block_rest_days,
            "scrape_page_wait_seconds": config.settings.scrape_page_wait_seconds,
            "scrape_scroll_delay_seconds": config.settings.scrape_scroll_delay_seconds,
            "scrape_scroll_count": config.settings.scrape_scroll_count,
            "fallback_probe_pages": config.settings.fallback_probe_pages,
            "save_every_category_urls": config.settings.save_every_category_urls,
            "navigation_wait_seconds": config.settings.navigation_wait_seconds,
            "navigation_hover_delay_seconds": config.settings.navigation_hover_delay_seconds,
            "navigation_post_hover_seconds": config.settings.navigation_post_hover_seconds,
            "link_crawler_post_goto_seconds": config.settings.link_crawler_post_goto_seconds,
        },
    }

    with open(config_path, "w") as f:
        json.dump(data, f, indent=2)
