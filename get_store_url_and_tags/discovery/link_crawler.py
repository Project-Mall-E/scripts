import asyncio
from collections import deque

from playwright.async_api import Page

from ..filters.robots_checker import RobotsChecker
from ..filters.url_classifier import URLClassifier
from ..utils.browser import BrowserPool
from ..utils.crawl_guard import CrawlGuard, StoreStopped, empty_result_reason
from ..utils.logger import get_logger
from ..utils.rate_limiter import RateLimiter
from ..utils.urls import abs_url, normalize_url
from .base import DiscoveredURL, DiscoveryStrategy, StoreDefinition
from .guarded_load import guarded_goto

logger = get_logger(__name__)


class LinkCrawlerDiscovery(DiscoveryStrategy):
    """
    Discovers category URLs by crawling internal links using BFS up to a depth limit.

    This is the most thorough but slowest discovery method.
    """

    name = "link_crawler"

    def __init__(
        self,
        max_depth: int = 2,
        max_pages: int | None = None,
        headless: bool = True,
        timeout: float = 30000,
        post_goto_seconds: float = 0.5,
        rate_limiter: RateLimiter | None = None,
        robots_checker: RobotsChecker | None = None,
        classifier: URLClassifier | None = None,
        pool: BrowserPool | None = None,
        guard: CrawlGuard | None = None,
    ):
        self.guard = guard
        self.max_depth = max_depth
        self.max_pages = max_pages  # None = the store's link_crawler_max_pages
        self.headless = headless
        self.timeout = timeout
        self.post_goto_seconds = post_goto_seconds
        self.rate_limiter = rate_limiter or RateLimiter()
        self.robots_checker = robots_checker or RobotsChecker()
        self._logged_delay: set[str] = set()
        self.classifier = classifier or URLClassifier()
        self._owns_pool = pool is None
        self.pool = pool or BrowserPool(headless=headless)

    async def close(self):
        """Close the browser only if this strategy started its own pool."""
        if self._owns_pool:
            await self.pool.close()

    async def _extract_links(self, page: Page, store: StoreDefinition) -> list[dict]:
        """Extract all links from the page."""
        links = []

        try:
            elements = await page.query_selector_all("a[href]")

            for element in elements:
                try:
                    href = await element.get_attribute("href")
                    text = await element.inner_text()

                    url = abs_url(href, store.homepage)
                    if url is None or not store.is_own_site(url):
                        continue

                    links.append(
                        {"url": normalize_url(url), "text": text.strip() if text else None}
                    )
                except Exception:
                    continue
        except Exception as e:
            logger.warning("[%s] Failed to extract links: %s", store.name, e)

        return links

    async def _get_page_metadata(self, page: Page) -> dict:
        """Extract page title and breadcrumb text."""
        metadata: dict[str, str | None] = {"title": None, "breadcrumbs": None}

        try:
            metadata["title"] = await page.title()
        except Exception:
            pass

        breadcrumb_selectors = [
            "[aria-label='breadcrumb']",
            ".breadcrumb",
            ".breadcrumbs",
            "#breadcrumb",
            "[data-testid='breadcrumb']",
        ]

        for selector in breadcrumb_selectors:
            try:
                element = await page.query_selector(selector)
                if element:
                    text = await element.inner_text()
                    metadata["breadcrumbs"] = " > ".join(
                        part.strip() for part in text.split("\n") if part.strip()
                    )
                    break
            except Exception:
                continue

        return metadata

    async def discover(self, store: StoreDefinition, **kwargs) -> list[DiscoveredURL]:
        """
        Discover category URLs by crawling links BFS-style.

        Args:
            store: Store definition

        Returns:
            List of discovered category URLs
        """
        logger.info(
            "[%s] Starting link crawler discovery (max_depth=%s)", store.name, self.max_depth
        )

        visited: set[str] = set()
        queue: deque = deque()
        discovered: list[DiscoveredURL] = []

        queue.append((store.homepage, 0, None))
        visited.add(normalize_url(store.homepage))

        classifier = URLClassifier(
            extra_category_patterns=store.extra_category_patterns,
            extra_exclude_patterns=store.extra_exclude_patterns,
            max_path_depth=store.max_path_depth,
        )

        max_pages = self.max_pages if self.max_pages is not None else store.link_crawler_max_pages
        pages_crawled = 0
        first_page_reason: str | None = None

        async with self.pool.page(store=store.name, keep_session=store.keep_session) as page:
            while queue and pages_crawled < max_pages:
                url, depth, nav_text = queue.popleft()

                if not await self.robots_checker.is_allowed(url):
                    continue

                robots_delay = await self.robots_checker.crawl_delay(url)
                if robots_delay and store.name not in self._logged_delay:
                    self._logged_delay.add(store.name)
                    logger.info(
                        "[%s] robots.txt Crawl-delay is %.1fs: used as the minimum delay",
                        store.name,
                        robots_delay,
                    )
                if self.guard is not None:
                    self.guard.set_robots_delay(store.name, robots_delay)
                else:
                    await self.rate_limiter.acquire(store.domain, min_delay=robots_delay)

                try:
                    logger.debug("[%s] Crawling (depth=%s): %s", store.name, depth, url)

                    if self.guard is not None:
                        response = await guarded_goto(
                            page, self.guard, store.name, url, self.timeout
                        )
                    else:
                        response = await page.goto(
                            url, wait_until="domcontentloaded", timeout=self.timeout
                        )

                    await asyncio.sleep(self.post_goto_seconds)

                    pages_crawled += 1

                    metadata = await self._get_page_metadata(page)

                    if classifier.is_category_url(url, store.homepage):
                        discovered.append(
                            DiscoveredURL(
                                url=url,
                                store_name=store.name,
                                nav_text=nav_text,
                                page_title=metadata["title"],
                                breadcrumb_text=metadata["breadcrumbs"],
                                discovery_method="link_crawler",
                                depth=depth,
                            )
                        )

                    links = await self._extract_links(page, store) if depth < self.max_depth else []

                    if pages_crawled == 1 and not links:
                        try:
                            body = await page.content()
                        except Exception:
                            body = None
                        first_page_reason = empty_result_reason(
                            getattr(response, "status", None), metadata["title"], body, 0
                        )

                    if depth < self.max_depth:
                        for link in links:
                            normalized = normalize_url(link["url"])
                            if normalized not in visited:
                                visited.add(normalized)
                                queue.append((link["url"], depth + 1, link["text"]))

                except StoreStopped as e:
                    logger.warning("[%s] Link crawler stopped: %s", store.name, e.reason)
                    break
                except Exception as e:
                    logger.warning("[%s] Failed to crawl %s: %s", store.name, url, e)
                    continue

            logger.info(
                "[%s] Link crawler crawled %s pages, found %s category URLs",
                store.name,
                pages_crawled,
                len(discovered),
            )
            if not discovered:
                logger.warning(
                    "[%s] Link crawler found no category URLs: %s",
                    store.name,
                    first_page_reason or "no page could be crawled (robots.txt or load errors)",
                )
            return discovered
