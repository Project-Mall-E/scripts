import asyncio
from urllib.parse import urlparse

from playwright.async_api import Browser, Page, async_playwright

from ..filters.url_classifier import URLClassifier
from ..utils.logger import get_logger
from .base import DiscoveredURL, DiscoveryStrategy, StoreDefinition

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
    ):
        self.headless = headless
        self.timeout = timeout
        self.wait_for_nav = wait_for_nav
        self.hover_delay_seconds = hover_delay_seconds
        self.post_hover_seconds = post_hover_seconds
        self.classifier = classifier or URLClassifier()
        self._browser: Browser | None = None
        self._playwright = None

    async def _get_browser(self) -> Browser:
        if self._browser is None or not self._browser.is_connected():
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(headless=self.headless)
        return self._browser

    async def close(self):
        if self._browser:
            await self._browser.close()
        if self._playwright:
            await self._playwright.stop()

    async def _create_page(self) -> Page:
        """Create a new page with stealth settings."""
        browser = await self._get_browser()
        context = await browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            viewport={"width": 1920, "height": 1080},
        )
        page = await context.new_page()

        await page.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', {
                get: () => undefined
            })
        """)

        return page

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

                    if href:
                        if href.startswith("/"):
                            parsed = urlparse(store.homepage)
                            href = f"{parsed.scheme}://{parsed.netloc}{href}"

                        links.append({"url": href, "text": text.strip() if text else None})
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

    async def discover(self, store: StoreDefinition, **kwargs) -> list[DiscoveredURL]:
        """
        Discover category URLs from navigation menus.

        Args:
            store: Store definition

        Returns:
            List of discovered category URLs with nav text
        """
        logger.info("[%s] Starting navigation discovery", store.name)

        page = await self._create_page()

        try:
            await page.goto(store.homepage, wait_until="domcontentloaded", timeout=self.timeout)

            await asyncio.sleep(self.wait_for_nav)

            await self._hover_nav_menus(page)
            await asyncio.sleep(self.post_hover_seconds)

            links = await self._extract_nav_links(page, store)
            logger.info("[%s] Extracted %s navigation links", store.name, len(links))

            classifier = URLClassifier(
                extra_category_patterns=store.extra_category_patterns,
                extra_exclude_patterns=store.extra_exclude_patterns,
                max_path_depth=store.max_path_depth,
            )

            discovered = []
            seen_urls = set()

            for link in links:
                url = link["url"].rstrip("/").split("#")[0]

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
            return discovered

        except Exception as e:
            logger.error("[%s] Navigation discovery failed: %s", store.name, e)
            return []
        finally:
            await page.context.close()
