"""One shared Playwright browser for discovery and scraping."""

import asyncio
import os
import random
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import unquote, urlsplit

from playwright.async_api import Browser, Page, async_playwright

from .logger import get_logger

logger = get_logger(__name__)

from ..config import DEFAULT_USER_AGENT as USER_AGENT
VIEWPORT = {"width": 1920, "height": 1080}
INIT_SCRIPT = """
    Object.defineProperty(navigator, 'webdriver', {
        get: () => undefined
    })
"""


class ProxyConfigError(Exception):
    """The proxy a store names is missing or malformed. The message never holds the proxy URL."""


def proxy_from_env(env_name: str, environ: dict[str, str] | None = None) -> dict[str, str]:
    """
    Build the Playwright proxy settings from the environment variable `env_name`.

    The variable holds one proxy URL, or several separated by commas (a pool): one is
    picked per call. Login comes from the URL (`http://user:pass@host:port`). Errors name
    the variable, never its value.
    """
    env = os.environ if environ is None else environ
    raw = env.get(env_name, "")
    urls = [u.strip() for u in raw.split(",") if u.strip()]
    if not urls:
        raise ProxyConfigError(f"Proxy variable {env_name} is not set or is empty")
    chosen = random.choice(urls)
    try:
        parts = urlsplit(chosen)
        host, port = parts.hostname, parts.port
    except ValueError:
        host = port = None
    if not parts.scheme or not host:
        raise ProxyConfigError(f"Proxy variable {env_name} does not hold a valid proxy URL")
    server = f"{parts.scheme}://{host}" + (f":{port}" if port else "")
    proxy = {"server": server}
    if parts.username:
        proxy["username"] = unquote(parts.username)
        proxy["password"] = unquote(parts.password or "")
    return proxy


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
        user_agent: str = USER_AGENT,
    ):
        self.headless = headless
        self.user_agent = user_agent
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
    async def page(self, proxy_env: str | None = None) -> AsyncIterator[Page]:
        """
        Yield a new stealth page; its context is closed even if the body raises.

        With `proxy_env`, the context uses the proxy in that environment variable. The
        proxy is fixed for the context's whole life (no rotation inside one session).
        A missing variable raises ProxyConfigError: it never falls back to a direct request.
        """
        options: dict[str, Any] = {"user_agent": self.user_agent, "viewport": VIEWPORT}
        if proxy_env:
            options["proxy"] = proxy_from_env(proxy_env)
        browser = await self._get_browser()
        context = await browser.new_context(**options)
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
