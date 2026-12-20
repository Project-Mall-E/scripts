"""One shared Playwright browser for discovery and scraping."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from playwright.async_api import Browser, Page, async_playwright

from .logger import get_logger

logger = get_logger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)
VIEWPORT = {"width": 1920, "height": 1080}
INIT_SCRIPT = """
    Object.defineProperty(navigator, 'webdriver', {
        get: () => undefined
    })
"""


class BrowserPool:
    """
    Starts Playwright and one browser on first use, then hands out pages.

    The first start is guarded by a lock, so parallel callers share one browser.
    Each `page()` gets its own context, which is always closed on exit.
    """

    def __init__(
        self,
        headless: bool = True,
        playwright_factory: Callable[[], Any] | None = None,
    ):
        self.headless = headless
        self._playwright_factory = playwright_factory or (lambda: async_playwright())
        self._lock = asyncio.Lock()
        self._playwright: Any = None
        self._browser: Browser | None = None

    async def _get_browser(self) -> Browser:
        async with self._lock:
            if self._browser is not None and not self._browser.is_connected():
                logger.warning("Browser disconnected; starting a new one")
                await self._stop()
            if self._browser is None:
                self._playwright = await self._playwright_factory().start()
                try:
                    self._browser = await self._playwright.chromium.launch(headless=self.headless)
                except BaseException:
                    await self._stop()
                    raise
            return self._browser

    @asynccontextmanager
    async def page(self) -> AsyncIterator[Page]:
        """Yield a new stealth page; its context is closed even if the body raises."""
        browser = await self._get_browser()
        context = await browser.new_context(user_agent=USER_AGENT, viewport=VIEWPORT)
        try:
            page = await context.new_page()
            await page.add_init_script(INIT_SCRIPT)
            yield page
        finally:
            await context.close()

    async def _stop(self) -> None:
        browser, playwright = self._browser, self._playwright
        self._browser = None
        self._playwright = None
        try:
            if browser is not None:
                await browser.close()
        finally:
            if playwright is not None:
                await playwright.stop()

    async def close(self) -> None:
        """Close the browser and stop Playwright. Safe to call when never started."""
        async with self._lock:
            await self._stop()
