import asyncio

from playwright.async_api import Page

from ..filters.url_classifier import URLClassifier
from ..utils.browser import BrowserPool
from ..utils.crawl_guard import CrawlGuard, StoreStopped, empty_result_reason
from ..utils.logger import get_logger
from ..utils.urls import abs_url, normalize_url
from .base import DiscoveredURL, DiscoveryStrategy, StoreDefinition
from .guarded_load import guarded_goto

logger = get_logger(__name__)


class NavigationDiscovery(DiscoveryStrategy):
    """
    Discovers category URLs by crawling navigation menus using Playwright.

    Handles JavaScript-rendered navigation and extracts link text for tagging.
    """

    name = "navigation"

    NAV_SELECTORS = [
        "nav a",
        "header a",
        "[role='navigation'] a",
        ".nav a",
        ".navigation a",
        ".menu a",
        ".main-nav a",
        ".primary-nav a",
        ".site-nav a",
        "#nav a",
        "#navigation a",
        "#menu a",
        "[data-nav] a",
        "[data-menu] a",
    ]

    def __init__(
        self,
        headless: bool = True,
        timeout: float = 30000,
        wait_for_nav: float = 1.5,
        hover_delay_seconds: float = 0.2,
        post_hover_seconds: float = 0.5,
        classifier: URLClassifier | None = None,
        pool: BrowserPool | None = None,
        guard: CrawlGuard | None = None,
    ):
        self.guard = guard
        self.headless = headless
        self.timeout = timeout
        self.wait_for_nav = wait_for_nav
        self.hover_delay_seconds = hover_delay_seconds
        self.post_hover_seconds = post_hover_seconds
        self.classifier = classifier or URLClassifier()
        self._owns_pool = pool is None
        self.pool = pool or BrowserPool(headless=headless)

    async def close(self):
        """Close the browser only if this strategy started its own pool."""
        if self._owns_pool:
            await self.pool.close()

    async def _extract_nav_links(self, page: Page, store: StoreDefinition) -> list[dict]:
        """Extract links from navigation elements."""
        links = []

        combined_selector = ", ".join(self.NAV_SELECTORS)

        try:
            elements = await page.query_selector_all(combined_selector)

            for element in elements:
                try:
                    href = await element.get_attribute("href")
                    text = await element.inner_text()

                    url = abs_url(href, store.homepage)
                    if url is not None and store.is_own_site(url):
                        links.append({"url": url, "text": text.strip() if text else None})
                except Exception:
                    continue

        except Exception as e:
            logger.warning("[%s] Failed to extract nav links: %s", store.name, e)

        return links

    async def _hover_nav_menus(self, page: Page) -> None:
        """Hover over main nav items to reveal dropdowns."""
        hover_selectors = [
            "nav > ul > li",
            "header nav li",
            ".nav > li",
            ".main-nav > li",
            "[role='navigation'] > ul > li",
        ]

        for selector in hover_selectors:
            try:
                items = await page.query_selector_all(selector)
                for item in items[:10]:
                    try:
                        await item.hover()
                        await asyncio.sleep(self.hover_delay_seconds)
                    except Exception:
                        continue
            except Exception:
                continue

    async def _get_page_title(self, page: Page) -> str | None:
        """Get the page title."""
        try:
            return await page.title()
        except Exception:
            return None

    async def _log_empty_reason(self, page: Page, response, store: StoreDefinition, count: int):
        """Log why the homepage gave no category URLs: HTTP status, title and bot-check markers."""
        status = getattr(response, "status", None)
        title = await self._get_page_title(page)
        try:
            body = await page.content()
        except Exception:
            body = None
        logger.warning(
            "[%s] Navigation found no category URLs: %s",
            store.name,
            empty_result_reason(status, title, body, count),
        )

    async def discover(self, store: StoreDefinition, **kwargs) -> list[DiscoveredURL]:
        """
        Discover category URLs from navigation menus.

        Args:
            store: Store definition

        Returns:
            List of discovered category URLs with nav text
        """
        logger.info("[%s] Starting navigation discovery", store.name)

        async with self.pool.page(store=store.name, keep_session=store.keep_session) as page:
            try:
                if self.guard is not None:
                    response = await guarded_goto(
                        page, self.guard, store.name, store.homepage, self.timeout
                    )
                else:
                    response = await page.goto(
                        store.homepage, wait_until="domcontentloaded", timeout=self.timeout
                    )

                await asyncio.sleep(self.wait_for_nav)

                await self._hover_nav_menus(page)
                await asyncio.sleep(self.post_hover_seconds)

                links = await self._extract_nav_links(page, store)
                logger.info("[%s] Extracted %s navigation links", store.name, len(links))
                if not links:
                    await self._log_empty_reason(page, response, store, len(links))

                classifier = URLClassifier(
                    extra_category_patterns=store.extra_category_patterns,
                    extra_exclude_patterns=store.extra_exclude_patterns,
                    max_path_depth=store.max_path_depth,
                )

                discovered = []
                seen_urls = set()

                for link in links:
                    url = normalize_url(link["url"])

                    if url in seen_urls:
                        continue
                    seen_urls.add(url)

                    if classifier.is_category_url(url, store.homepage):
                        discovered.append(
                            DiscoveredURL(
                                url=link["url"],
                                store_name=store.name,
                                nav_text=link["text"],
                                discovery_method="navigation",
                            )
                        )

                logger.info(
                    "[%s] Navigation discovery found %s category URLs",
                    store.name,
                    len(discovered),
                )
                if links and not discovered:
                    await self._log_empty_reason(page, response, store, len(links))
                return discovered

            except StoreStopped as e:
                logger.warning("[%s] Navigation discovery stopped: %s", store.name, e.reason)
                return []
            except Exception as e:
                logger.error("[%s] Navigation discovery failed: %s", store.name, e)
                return []
