import asyncio
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import aiohttp

from ..utils.crawl_guard import CrawlGuard
from ..utils.logger import get_logger
from ..utils.retry import retry_async

logger = get_logger(__name__)


class RobotsFetchError(Exception):
    """robots.txt could not be read (5xx, timeout or connection error)."""


class _DisallowAll(RobotFileParser):
    """Parser that blocks every URL: used when robots.txt is unreachable (RFC 9309 2.3.1.4)."""

    def can_fetch(self, useragent: str, url: str) -> bool:
        return False


class RobotsChecker:
    """
    Checks URLs against robots.txt rules, following RFC 9309.

    - 200: parse the rules.
    - 4xx: no robots.txt, so allow everything.
    - 5xx, timeout or connection error: retry `max_retries` times, then disallow
      everything on that domain for this run and log a WARNING.

    Caches the result per domain to avoid repeated fetches.
    """

    def __init__(
        self,
        timeout: float = 10.0,
        agent: str = "ClothingAggregatorBot",
        max_retries: int = 3,
        base_delay: float = 1.0,
        guard: CrawlGuard | None = None,
        request_agent: str | None = None,
    ):
        self.guard = guard  # keeps ETag / Last-Modified and the robots.txt text between runs
        self.timeout = timeout
        self.agent = agent  # product token the robots.txt rules are matched against
        self.request_agent = (
            request_agent or agent
        )  # User-Agent header sent on the robots.txt request
        self.max_retries = max_retries
        self.base_delay = base_delay
        self._parsers: dict[str, RobotFileParser | None] = {}
        self._fetch_locks: dict[str, asyncio.Lock] = {}

    def _get_robots_url(self, url: str) -> str:
        """Get the robots.txt URL for a given URL."""
        parsed = urlparse(url)
        return f"{parsed.scheme}://{parsed.netloc}/robots.txt"

    def _get_domain(self, url: str) -> str:
        """Extract domain from URL."""
        return urlparse(url).netloc

    async def _fetch_once(self, robots_url: str) -> RobotFileParser | None:
        """One request. Returns a parser (200), None (4xx), or raises RobotsFetchError."""
        async with aiohttp.ClientSession() as session:
            async with session.get(
                robots_url,
                timeout=aiohttp.ClientTimeout(total=self.timeout),
                headers={
                    "User-Agent": self.request_agent,
                    **(self.guard.conditional_headers(robots_url) if self.guard else {}),
                },
            ) as response:
                saved = (
                    self.guard.cached_body(robots_url)
                    if self.guard and response.status == 304
                    else None
                )
                if response.status == 200 or saved is not None:
                    if saved is None:
                        text = await response.text()
                        if self.guard:
                            self.guard.remember_http(robots_url, response.headers, text)
                    else:
                        text = saved
                    parser = RobotFileParser()
                    parser.set_url(robots_url)
                    parser.parse(text.splitlines())
                    return parser
                if 400 <= response.status < 500:
                    return None
                raise RobotsFetchError(f"status {response.status}")

    async def _fetch_robots(self, domain: str, robots_url: str) -> RobotFileParser | None:
        """
        Fetch and parse robots.txt for a domain.

        Returns None when every URL is allowed. A domain that cannot be read gets a
        parser that blocks every URL.
        """
        if domain not in self._fetch_locks:
            self._fetch_locks[domain] = asyncio.Lock()

        async with self._fetch_locks[domain]:
            if domain in self._parsers:
                return self._parsers[domain]

            parser: RobotFileParser | None
            try:
                parser = await retry_async(
                    self._fetch_once,
                    robots_url,
                    max_retries=self.max_retries,
                    base_delay=self.base_delay,
                    exceptions=(RobotsFetchError, aiohttp.ClientError, TimeoutError, OSError),
                )
            except (RobotsFetchError, aiohttp.ClientError, TimeoutError, OSError) as e:
                logger.warning(
                    "robots.txt for %s is unreachable (%s); disallowing all URLs for this run",
                    domain,
                    e,
                )
                parser = _DisallowAll()

            self._parsers[domain] = parser
            return parser

    async def crawl_delay(self, url: str) -> float | None:
        """
        Seconds the store's robots.txt asks us to wait between requests, or None.

        Uses the group for our agent and falls back to the `*` group (urllib does both).
        A missing, unreadable or negative value gives None.
        """
        parser = await self._fetch_robots(self._get_domain(url), self._get_robots_url(url))
        if parser is None or isinstance(parser, _DisallowAll):
            return None
        raw = parser.crawl_delay(self.agent)
        if raw is None:
            return None
        try:
            delay = float(raw)
        except (TypeError, ValueError):
            return None
        return delay if delay > 0 else None

    async def is_allowed(self, url: str) -> bool:
        """
        Check if a URL is allowed by robots.txt.

        Args:
            url: The URL to check

        Returns:
            True if the URL is allowed (or robots.txt returned 4xx). False when robots.txt
            could not be read (5xx, timeout, connection error).
        """
        domain = self._get_domain(url)
        robots_url = self._get_robots_url(url)

        parser = await self._fetch_robots(domain, robots_url)

        if parser is None:
            return True

        allowed = parser.can_fetch(self.agent, url)
        if not allowed:
            logger.info("URL blocked by robots.txt: %s", url)

        return allowed

    async def filter_allowed(self, urls: list[str]) -> list[str]:
        """
        Filter a list of URLs to only those allowed by robots.txt.

        Args:
            urls: List of URLs to filter

        Returns:
            List of allowed URLs
        """
        results = await asyncio.gather(*[self.is_allowed(url) for url in urls])
        return [url for url, allowed in zip(urls, results, strict=False) if allowed]
