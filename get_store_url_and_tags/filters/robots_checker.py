import asyncio
from collections.abc import Iterable
from urllib.parse import urlparse

import aiohttp
from protego import Protego

from ..utils.crawl_guard import CrawlGuard
from ..utils.logger import get_logger
from ..utils.retry import retry_async
from ..utils.urls import same_site

logger = get_logger(__name__)


class RobotsFetchError(Exception):
    """robots.txt could not be read (5xx, timeout or connection error)."""


# Used when robots.txt is unreachable (RFC 9309 2.3.1.4) or refused: every URL is blocked.
_DISALLOW_ALL = "User-agent: *\nDisallow: /\n"


class RobotsChecker:
    """
    Checks URLs against robots.txt rules, following RFC 9309.

    `*` and a closing `$` in a rule path are wildcards, and the longest matching rule
    wins (Allow on a tie).

    - 200: parse the rules.
    - 401 or 403: the site refused the request, so disallow everything on that domain
      for this run and log a WARNING. This is stricter than RFC 9309 on purpose. A domain
      in `read_by_hand` (the owner read its rules) is allowed instead.
    - other 4xx: no robots.txt, so allow everything.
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
        read_by_hand: Iterable[str] = (),
    ):
        self.guard = guard  # keeps ETag / Last-Modified and the robots.txt text between runs
        self.timeout = timeout
        self.agent = agent  # product token the robots.txt rules are matched against
        self.request_agent = (
            request_agent or agent
        )  # User-Agent header sent on the robots.txt request
        self.max_retries = max_retries
        self.base_delay = base_delay
        self.read_by_hand = tuple(read_by_hand)  # domains where a 401/403 does not block
        self._refusals: dict[str, str] = {}  # domain -> why its robots.txt refusal blocks it
        self._parsers: dict[str, Protego | None] = {}
        self._fetch_locks: dict[str, asyncio.Lock] = {}

    def _get_robots_url(self, url: str) -> str:
        """Get the robots.txt URL for a given URL."""
        parsed = urlparse(url)
        return f"{parsed.scheme}://{parsed.netloc}/robots.txt"

    def _get_domain(self, url: str) -> str:
        """Extract domain from URL."""
        return urlparse(url).netloc

    async def _fetch_once(self, robots_url: str) -> Protego | None:
        """
        One request. Returns a parser (200, or a 401/403 that blocks), None (allow all),
        or raises RobotsFetchError.
        """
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
                    # A byte order mark would hide the first line of the file.
                    return Protego.parse(text.removeprefix("\ufeff"))
                if response.status in (401, 403):
                    return self._refused(robots_url, response.status)
                if 400 <= response.status < 500:
                    return None
                raise RobotsFetchError(f"status {response.status}")

    def _refused(self, robots_url: str, status: int) -> Protego | None:
        """What a 401 or 403 means for this domain: block it, unless the owner read the rules."""
        domain = self._get_domain(robots_url)
        if any(same_site(robots_url, allowed) for allowed in self.read_by_hand):
            logger.info(
                "robots.txt for %s answered HTTP %d; the rules were read by hand, going on",
                domain,
                status,
            )
            return None
        reason = f"robots.txt for {domain} answered HTTP {status}"
        self._refusals[domain] = reason
        logger.warning("%s; disallowing all URLs for this run", reason)
        return Protego.parse(_DISALLOW_ALL)

    async def refusal(self, url: str) -> str | None:
        """Why a 401 or 403 on robots.txt blocks the URL's domain, or None when none does."""
        domain = self._get_domain(url)
        await self._fetch_robots(domain, self._get_robots_url(url))
        return self._refusals.get(domain)

    async def _fetch_robots(self, domain: str, robots_url: str) -> Protego | None:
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

            parser: Protego | None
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
                parser = Protego.parse(_DISALLOW_ALL)

            self._parsers[domain] = parser
            return parser

    async def crawl_delay(self, url: str) -> float | None:
        """
        Seconds the store's robots.txt asks us to wait between requests, or None.

        Uses the group for our agent and falls back to the `*` group (protego does both).
        A missing, unreadable, zero or negative value gives None.
        """
        parser = await self._fetch_robots(self._get_domain(url), self._get_robots_url(url))
        if parser is None:
            return None
        delay = parser.crawl_delay(self.agent)
        return delay if delay else None

    async def is_allowed(self, url: str) -> bool:
        """
        Check if a URL is allowed by robots.txt.

        Args:
            url: The URL to check

        Returns:
            True if the URL is allowed (or there is no robots.txt). False when robots.txt
            was refused (401, 403) or could not be read (5xx, timeout, connection error).
        """
        domain = self._get_domain(url)
        robots_url = self._get_robots_url(url)

        parser = await self._fetch_robots(domain, robots_url)

        if parser is None:
            return True

        allowed = parser.can_fetch(url, self.agent)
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
