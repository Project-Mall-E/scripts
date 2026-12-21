"""Discovery orchestrator: runs strategies and returns tagged StoreLinks via pipeline."""

import asyncio

from .config import Config, load_config
from .discovery.cache import DiscoveryCache
from .discovery.link_crawler import LinkCrawlerDiscovery
from .discovery.navigation import NavigationDiscovery
from .discovery.pipeline import process as pipeline_process
from .discovery.sitemap import SitemapDiscovery
from .filters.robots_checker import RobotsChecker
from .models import DiscoveredURL, StoreDefinition, StoreLink
from .tagging.normalizer import TagNormalizer
from .tagging.rules import TagExtractor
from .utils.browser import BrowserPool
from .utils.crawl_guard import CrawlGuard
from .utils.logger import get_logger
from .utils.rate_limiter import RateLimiter

logger = get_logger(__name__)


class DiscoveryOrchestrator:
    """
    Orchestrates URL discovery: runs strategies per store, then pipeline (filter, dedupe, tag).
    Returns List[StoreLink]. Dump/output is handled by the app layer.
    """

    def __init__(
        self,
        config: Config | None = None,
        headless: bool = True,
        pool: BrowserPool | None = None,
        guard: CrawlGuard | None = None,
        cache: DiscoveryCache | None = None,
    ):
        self.cache = cache  # saved URL lists; None = discover on every run
        self.guard = guard  # paces and counts navigation and link crawler page loads
        self.config = config or load_config()
        self.headless = headless
        self._owns_pool = pool is None
        self.pool = pool or BrowserPool(
            headless=headless, user_agent=self.config.settings.user_agent
        )
        # store name -> strategies that found URLs ("sitemap", "seed", ...); read by the run summary
        self.strategies_used: dict[str, str] = {}
        # stores whose URLs came from the saved list this run; read by the run summary
        self.cached_stores: set[str] = set()

        self.rate_limiter = RateLimiter(
            default_delay=self.config.settings.rate_limit_seconds,
            jitter_seconds=self.config.settings.rate_limit_jitter,
        )
        self.robots_checker = RobotsChecker(
            timeout=self.config.settings.request_timeout_seconds,
            agent=self.config.settings.robots_agent,
            max_retries=self.config.settings.max_retries,
        )
        self.tag_extractor = TagExtractor()
        self.tag_normalizer = TagNormalizer()

        self._sitemap_discovery = SitemapDiscovery(
            timeout=self.config.settings.request_timeout_seconds
        )
        self._nav_discovery = NavigationDiscovery(
            headless=headless,
            pool=self.pool,
            timeout=self.config.settings.request_timeout_seconds * 1000,
            wait_for_nav=self.config.settings.navigation_wait_seconds,
            hover_delay_seconds=self.config.settings.navigation_hover_delay_seconds,
            post_hover_seconds=self.config.settings.navigation_post_hover_seconds,
            guard=guard,
        )
        self._link_discovery = LinkCrawlerDiscovery(
            max_depth=self.config.settings.max_crawl_depth,
            headless=headless,
            pool=self.pool,
            timeout=self.config.settings.request_timeout_seconds * 1000,
            post_goto_seconds=self.config.settings.link_crawler_post_goto_seconds,
            rate_limiter=self.rate_limiter,
            robots_checker=self.robots_checker,
            guard=guard,
        )

    async def _discover_store(self, store: StoreDefinition) -> list[DiscoveredURL]:
        """Use the saved URL list of the store when it is fresh, else run discovery and save it."""
        if store.disabled_reason or self.cache is None:
            return await self._discover_fresh(store)

        saved = self.cache.get(store.name, store.homepage, store.discovery_strategy)
        if saved is not None:
            self.cached_stores.add(store.name)
            self.strategies_used[store.name] = "+".join(
                dict.fromkeys(u.discovery_method for u in saved)
            )
            logger.info(
                "[%s] Using %d saved URLs (younger than %s days); --refresh-discovery runs discovery",
                store.name,
                len(saved),
                self.cache.max_age_days,
            )
            return saved

        discovered = await self._discover_fresh(store)
        # Seed URLs come from the config, not from a discovery; they are not worth saving.
        found = [u for u in discovered if u.discovery_method != "seed"]
        if found:
            self.cache.put(store.name, store.homepage, store.discovery_strategy, discovered)
        elif self.cache.has_entry(store.name):
            logger.warning(
                "[%s] Discovery found 0 URLs; keeping the saved URL list from the earlier run",
                store.name,
            )
        return discovered

    async def _discover_fresh(self, store: StoreDefinition) -> list[DiscoveredURL]:
        """
        Run discovery strategies for a single store.

        Tries strategies in order based on store.discovery_strategy:
        - "auto": sitemap -> navigation -> link_crawler (stops when results found)
        - "sitemap": sitemap only
        - "navigation": navigation only
        - "links": link_crawler only
        """
        if store.disabled_reason:
            self.strategies_used[store.name] = "disabled"
            logger.info("[%s] Skipped: store is disabled (%s)", store.name, store.disabled_reason)
            return []

        if self.guard is not None:
            self.guard.apply_rest(store.name)  # a resting store loads no browser page

        logger.info("[%s] Starting discovery (strategy=%s)", store.name, store.discovery_strategy)

        discovered = []
        tried = []
        used: list[str] = []

        if store.discovery_strategy in ("auto", "sitemap"):
            tried.append("sitemap")
            try:
                results = await self._sitemap_discovery.discover(store)
                discovered.extend(results)
                if results:
                    used.append("sitemap")

                if results and store.discovery_strategy == "auto":
                    logger.info(
                        "[%s] Sitemap found %d URLs, skipping other strategies",
                        store.name,
                        len(results),
                    )
                    self.strategies_used[store.name] = "+".join(used)
                    return discovered
            except Exception as e:
                logger.error("[%s] Sitemap discovery failed: %s", store.name, e)

        if store.discovery_strategy in ("auto", "navigation"):
            tried.append("navigation")
            try:
                results = await self._nav_discovery.discover(store)
                discovered.extend(results)
                if results:
                    used.append("navigation")

                if results and store.discovery_strategy == "auto":
                    logger.info(
                        "[%s] Navigation found %d URLs, skipping link crawler",
                        store.name,
                        len(results),
                    )
                    self.strategies_used[store.name] = "+".join(used)
                    return discovered
            except Exception as e:
                logger.error("[%s] Navigation discovery failed: %s", store.name, e)

        if store.discovery_strategy in ("auto", "links"):
            tried.append("links")
            try:
                results = await self._link_discovery.discover(store)
                discovered.extend(results)
                if results:
                    used.append("links")
            except Exception as e:
                logger.error("[%s] Link crawler discovery failed: %s", store.name, e)

        if not discovered and store.seed_urls:
            used.append("seed")
            logger.info(
                "[%s] No URLs from %s; using %d seed URLs",
                store.name,
                ", ".join(tried),
                len(store.seed_urls),
            )
            discovered = [
                DiscoveredURL(url=url, store_name=store.name, discovery_method="seed")
                for url in store.seed_urls
            ]

        self.strategies_used[store.name] = "+".join(used) or "none"
        if not discovered:
            logger.warning(
                "[%s] Discovery found 0 URLs (strategies tried: %s)",
                store.name,
                ", ".join(tried) or "none",
            )
        else:
            logger.info("[%s] Discovery complete: %d total URLs", store.name, len(discovered))
        return discovered

    async def run(
        self,
        stores: list[str] | None = None,
        sequential: bool = False,
    ) -> list[StoreLink]:
        """
        Run discovery for configured stores, then filter/dedupe/tag via pipeline.

        Args:
            stores: List of store names to process (None = all)
            sequential: If True, run one store at a time; otherwise run stores in parallel

        Returns:
            List of discovered and tagged StoreLinks (no dump; caller handles output).
        """
        stores_to_process = self.config.stores
        if stores:
            stores_to_process = [s for s in stores_to_process if s.name in stores]

        if not stores_to_process:
            logger.warning("No stores to process")
            return []

        logger.info(
            "Starting discovery for %d stores (%s)",
            len(stores_to_process),
            "sequential" if sequential else "parallel",
        )

        all_discovered: list[DiscoveredURL] = []
        if sequential:
            for store in stores_to_process:
                try:
                    urls = await self._discover_store(store)
                    all_discovered.extend(urls)
                except Exception as e:
                    logger.exception("[%s] Discovery failed: %s", store.name, e)
        else:
            results = await asyncio.gather(
                *[self._discover_store(store) for store in stores_to_process],
                return_exceptions=True,
            )
            for store, result in zip(stores_to_process, results, strict=False):
                if isinstance(result, Exception):
                    logger.error("[%s] Discovery failed: %s", store.name, result, exc_info=True)
                else:
                    all_discovered.extend(result)

        entries = await pipeline_process(
            all_discovered,
            self.robots_checker,
            self.tag_extractor,
            self.tag_normalizer,
        )

        return entries

    async def close(self) -> None:
        """Clean up resources."""
        await self._sitemap_discovery.close()
        await self._nav_discovery.close()
        await self._link_discovery.close()
        if self._owns_pool:
            await self.pool.close()
