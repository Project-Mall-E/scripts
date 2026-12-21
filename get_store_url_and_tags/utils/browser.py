"""One shared Playwright browser for discovery and scraping."""

import asyncio
import os
import random
import re
import shutil
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import unquote, urlsplit

from playwright.async_api import Browser, Page, async_playwright

from .logger import get_logger

logger = get_logger(__name__)

_MAJOR_RE = re.compile(r"Chrome/(\d+)")
VIEWPORT = {"width": 1920, "height": 1080}
INIT_SCRIPT = """
    Object.defineProperty(navigator, 'webdriver', {
        get: () => undefined
    })
"""


def user_agent_major(user_agent: str) -> int | None:
    """Chrome major version named in a user agent string, or None."""
    match = _MAJOR_RE.search(user_agent)
    return int(match.group(1)) if match else None


def version_mismatch(user_agent: str, browser_version: str) -> bool:
    """True when the user agent names a different Chrome major than the browser in use."""
    major = user_agent_major(user_agent)
    return major is not None and str(major) != browser_version.split(".")[0]


def own_user_agent(browser_version: str, platform: str | None = None) -> str:
    """
    The user agent a real Chrome of this version sends: Playwright's own string with only
    the `HeadlessChrome` token changed to `Chrome`, and the version reduced to the major
    (`Chrome/145.0.0.0`) as released Chrome does. The major matches the browser's client hints.
    """
    platform = platform or sys.platform
    if platform.startswith("win"):
        system = "Windows NT 10.0; Win64; x64"
    elif platform == "darwin":
        system = "Macintosh; Intel Mac OS X 10_15_7"
    else:
        system = "X11; Linux x86_64"
    major = browser_version.split(".")[0]
    return (
        f"Mozilla/5.0 ({system}) AppleWebKit/537.36 (KHTML, like Gecko) "
        f"Chrome/{major}.0.0.0 Safari/537.36"
    )


class DisplayError(Exception):
    """A headed browser was asked for, but there is no display and Xvfb could not provide one."""


async def start_xvfb() -> tuple[Any, str]:
    """
    Start Xvfb on a free display and return (process, display), e.g. (proc, ":99").

    Xvfb picks the display number itself (`-displayfd`), so parallel runs do not clash.
    Raises DisplayError when Xvfb is not installed or does not start.
    """
    exe = shutil.which("Xvfb")
    if exe is None:
        raise DisplayError(
            "A headed browser needs a display, but DISPLAY is not set and Xvfb is not installed "
            "(Debian/Ubuntu: apt install xvfb)"
        )
    read_fd, write_fd = os.pipe()
    try:
        proc = await asyncio.create_subprocess_exec(
            exe,
            "-displayfd",
            str(write_fd),
            "-screen",
            "0",
            f"{VIEWPORT['width']}x{VIEWPORT['height']}x24",
            "-nolisten",
            "tcp",
            pass_fds=(write_fd,),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError as exc:
        os.close(read_fd)
        raise DisplayError(f"Xvfb could not be started: {exc}") from exc
    finally:
        os.close(write_fd)
    try:
        line = await asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(None, lambda: os.read(read_fd, 32)),
            timeout=10,
        )
    except (TimeoutError, OSError):
        line = b""
    finally:
        os.close(read_fd)
    number = line.decode(errors="ignore").strip()
    if not number.isdigit():
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        raise DisplayError("Xvfb started but did not report a display number")
    return proc, f":{number}"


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
    Starts Playwright and one browser per headless mode on first use, then hands out pages.

    The first start is guarded by a lock, so parallel callers share one browser. A page
    asked for with `headless=False` (a store that needs a headed browser) comes from a
    separate headed browser. On Linux without a display, that browser runs under Xvfb.
    Each `page()` gets its own context, which is always closed on exit.
    """

    def __init__(
        self,
        headless: bool = True,
        playwright_factory: Callable[[], Any] | None = None,
        user_agent: str | None = None,
        xvfb_starter: Callable[[], Any] | None = None,
        channel: str | None = None,
    ):
        self.headless = headless
        # None or "" = use the browser's own user agent, with only HeadlessChrome replaced.
        self.user_agent = user_agent or None
        self.channel = channel or None  # e.g. "chrome" = installed Google Chrome
        self._detected_ua: dict[bool, str] = {}
        self._playwright_factory = playwright_factory or (lambda: async_playwright())
        self._xvfb_starter = xvfb_starter or start_xvfb
        self._lock = asyncio.Lock()
        self._playwright: Any = None
        self._browsers: dict[bool, Browser] = {}
        self._xvfb: Any = None
        self._display: str | None = None

    async def _ensure_display(self) -> dict[str, str] | None:
        """Launch env for a headed browser: None when a display exists, else start Xvfb."""
        if sys.platform != "linux" or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            return None
        if self._xvfb is not None and self._xvfb.returncode is not None:
            self._xvfb = None  # Xvfb died; start a new one
        if self._xvfb is None:
            self._xvfb, self._display = await self._xvfb_starter()
            logger.info("Started Xvfb on display %s for headed browsers", self._display)
        return {**os.environ, "DISPLAY": self._display or ""}

    async def _get_browser(self, headless: bool | None = None) -> Browser:
        mode = self.headless if headless is None else headless
        async with self._lock:
            browser = self._browsers.get(mode)
            if browser is not None and not browser.is_connected():
                logger.warning("Browser disconnected; starting a new one")
                await self._stop()
                browser = None
            if browser is None:
                launch_args: dict[str, Any] = {"headless": mode}
                if self.channel:
                    launch_args["channel"] = self.channel
                if not mode:
                    env = await self._ensure_display()
                    if env is not None:
                        launch_args["env"] = env
                if self._playwright is None:
                    self._playwright = await self._playwright_factory().start()
                try:
                    browser = await self._playwright.chromium.launch(**launch_args)
                except BaseException:
                    if not self._browsers:
                        await self._stop()
                    raise
                self._browsers[mode] = browser
                self._detected_ua.pop(mode, None)
            return browser

    async def _user_agent_for(self, browser: Browser, mode: bool) -> str:
        """The configured user agent, else the one the browser itself would send (see own_user_agent)."""
        if self.user_agent:
            if mode not in self._detected_ua:
                self._detected_ua[mode] = self.user_agent
                if version_mismatch(self.user_agent, browser.version):
                    logger.warning(
                        "Configured user agent names Chrome %s but the browser is %s",
                        user_agent_major(self.user_agent),
                        browser.version,
                    )
            return self.user_agent
        if mode not in self._detected_ua:
            self._detected_ua[mode] = own_user_agent(str(browser.version))
        return self._detected_ua[mode]

    @asynccontextmanager
    async def page(
        self, proxy_env: str | None = None, headless: bool | None = None
    ) -> AsyncIterator[Page]:
        """
        Yield a new stealth page; its context is closed even if the body raises.

        With `headless=False` the page comes from the headed browser even when the pool
        is headless (None = the pool's own mode). A headed browser with no display and
        no Xvfb raises DisplayError.

        With `proxy_env`, the context uses the proxy in that environment variable. The
        proxy is fixed for the context's whole life (no rotation inside one session).
        A missing variable raises ProxyConfigError: it never falls back to a direct request.
        """
        options: dict[str, Any] = {"viewport": VIEWPORT}
        if proxy_env:
            options["proxy"] = proxy_from_env(proxy_env)
        browser = await self._get_browser(headless)
        options["user_agent"] = await self._user_agent_for(
            browser, self.headless if headless is None else headless
        )
        context = await browser.new_context(**options)
        try:
            page = await context.new_page()
            await page.add_init_script(INIT_SCRIPT)
            yield page
        finally:
            await context.close()

    async def _stop(self) -> None:
        browsers, playwright, xvfb = list(self._browsers.values()), self._playwright, self._xvfb
        self._browsers = {}
        self._playwright = None
        self._xvfb = None
        self._display = None
        try:
            for browser in browsers:
                try:
                    await browser.close()
                except Exception:
                    logger.debug("Closing a browser failed", exc_info=True)
        finally:
            try:
                if playwright is not None:
                    await playwright.stop()
            finally:
                if xvfb is not None and xvfb.returncode is None:
                    xvfb.terminate()
                    await xvfb.wait()

    async def close(self) -> None:
        """Close the browser and stop Playwright. Safe to call when never started."""
        async with self._lock:
            await self._stop()
