import asyncio
import re
import xml.etree.ElementTree as ET
from urllib.parse import urlparse

import aiohttp

from ..config import Settings
from ..filters.url_classifier import URLClassifier
from ..utils.crawl_guard import BLOCK_STATUSES, CrawlGuard, block_reason
from ..utils.logger import get_logger
from ..utils.retry import retry_with_backoff
from .base import DiscoveredURL, DiscoveryStrategy, StoreDefinition

logger = get_logger(__name__)

SITEMAP_NAMESPACE = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}


class SitemapDiscovery(DiscoveryStrategy):
    """
    Discovers category URLs by parsing sitemap.xml files.

    Handles both simple sitemaps and sitemap indexes.
    """

    name = "sitemap"

    def __init__(
        self,
        timeout: float = 30.0,
        max_sitemaps: int = 10,
        classifier: URLClassifier | None = None,
        guard: CrawlGuard | None = None,
        user_agent: str | None = None,
    ):
        # Default comes from Settings; the orchestrator passes the configured http_agent.
        self.user_agent = user_agent or Settings().http_agent
        self.guard = guard  # keeps ETag / Last-Modified and the sitemap text between runs
        self.timeout = timeout
        self.max_sitemaps = max_sitemaps
        self.classifier = classifier or URLClassifier()
        self._session: aiohttp.ClientSession | None = None
        self._fail_notes: list[str] = []

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout),
                headers={"User-Agent": self.user_agent},
            )
        return self._session

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()

    @retry_with_backoff(max_retries=2, exceptions=(aiohttp.ClientError, asyncio.TimeoutError))
    async def _fetch_sitemap_with_retry(self, url: str) -> str | None:
        """Fetch sitemap content; network errors propagate so the retry can run."""
        session = await self._get_session()
        headers = self.guard.conditional_headers(url) if self.guard else {}
        request = session.get(url, headers=headers) if headers else session.get(url)
        async with request as response:
            if response.status == 304 and self.guard:
                saved = self.guard.cached_body(url)
                if saved is not None:
                    logger.info("Sitemap %s not modified (304): using the saved copy", url)
                    return saved
            if response.status == 200:
                text = await response.text()
                if self.guard:
                    self.guard.remember_http(url, response.headers, text)
                return text
            logger.warning("Sitemap %s answered status %s", url, response.status)
            body = await response.text() if response.status in BLOCK_STATUSES else None
            reason = block_reason(response.status, None, body) or f"HTTP {response.status}"
            self._fail_notes.append(f"{url}: {reason}")
            return None

    async def _fetch_sitemap(self, url: str) -> str | None:
        """Fetch sitemap content from URL, retrying network errors; None if it still fails."""
        try:
            return await self._fetch_sitemap_with_retry(url)
        except (aiohttp.ClientError, TimeoutError) as e:
            logger.warning("Failed to fetch sitemap %s: %s", url, e)
            return None

    def _parse_sitemap_index(self, content: str) -> list[str]:
        """Parse sitemap index XML to get sitemap URLs."""
        try:
            root = ET.fromstring(content)
            urls = []

            for sitemap in root.findall(".//sm:sitemap/sm:loc", SITEMAP_NAMESPACE):
                if sitemap.text:
                    urls.append(sitemap.text.strip())

            if not urls:
                for sitemap in root.findall(".//sitemap/loc"):
                    if sitemap.text:
                        urls.append(sitemap.text.strip())

            return urls
        except ET.ParseError as e:
            logger.warning("Failed to parse sitemap index: %s", e)
            return []

    def _parse_sitemap_urls(self, content: str) -> list[str]:
        """Parse sitemap XML to get page URLs."""
        return [url for url, _ in self._parse_sitemap_entries(content)]

    def _parse_sitemap_entries(self, content: str) -> list[tuple[str, str | None]]:
        """Parse sitemap XML to get (page URL, lastmod or None) pairs."""
        try:
            root = ET.fromstring(content)
        except ET.ParseError as e:
            logger.warning("Failed to parse sitemap: %s", e)
            return []

        entries: list[tuple[str, str | None]] = []
        for url_elem in [*root.findall(".//sm:url", SITEMAP_NAMESPACE), *root.findall(".//url")]:
            loc = url_elem.find("sm:loc", SITEMAP_NAMESPACE)
            if loc is None:
                loc = url_elem.find("loc")
            if loc is None or not loc.text:
                continue
            mod = url_elem.find("sm:lastmod", SITEMAP_NAMESPACE)
            if mod is None:
                mod = url_elem.find("lastmod")
            lastmod = (
                mod.text.strip() if mod is not None and mod.text and mod.text.strip() else None
            )
            entries.append((loc.text.strip(), lastmod))
        if not entries:
            logger.warning(
                "Sitemap lists 0 URLs (%s characters, root element %s)",
                len(content),
                root.tag.rsplit("}", 1)[-1],
            )
        return entries

    @staticmethod
    def _prefer_category_sitemaps(child_urls: list[str]) -> list[str]:
        """Use category sitemaps when the index names them; always drop product sitemaps."""
        category = [u for u in child_urls if re.search(r"categor|collection", u, re.IGNORECASE)]
        if category:
            return category
        return [u for u in child_urls if not re.search(r"product", u, re.IGNORECASE)] or child_urls

    def _is_sitemap_index(self, content: str) -> bool:
        """Check if content is a sitemap index (contains other sitemaps)."""
        return "<sitemapindex" in content.lower()

    def _collect(self, content: str, urls: list[str], lastmods: dict[str, str]) -> None:
        for url, lastmod in self._parse_sitemap_entries(content):
            urls.append(url)
            if lastmod:
                lastmods[url] = lastmod

    async def discover(self, store: StoreDefinition, **kwargs) -> list[DiscoveredURL]:
        """
        Discover category URLs from store's sitemap.

        Args:
            store: Store definition

        Returns:
            List of discovered category URLs
        """
        logger.info("[%s] Starting sitemap discovery", store.name)

        parsed = urlparse(store.homepage)
        base_url = f"{parsed.scheme}://{parsed.netloc}"

        sitemap_urls_to_try = [
            *store.sitemap_urls,
            f"{base_url}/sitemap.xml",
            f"{base_url}/sitemap_index.xml",
            f"{base_url}/sitemaps/sitemap.xml",
        ]

        all_page_urls: list[str] = []
        lastmods: dict[str, str] = {}
        self._fail_notes = []

        for sitemap_url in sitemap_urls_to_try:
            content = await self._fetch_sitemap(sitemap_url)
            if not content:
                continue

            logger.info("[%s] Found sitemap at %s", store.name, sitemap_url)

            if self._is_sitemap_index(content):
                listed_children = self._parse_sitemap_index(content)
                # A store with a category list needs the sitemaps that name those categories,
                # and a shop can list a dozen product sitemaps before them. The list bounds
                # what is read, so looking through the whole index reads no extra pages.
                if not store.category_allow_list:
                    listed_children = listed_children[: self.max_sitemaps]
                child_sitemaps = self._prefer_category_sitemaps(listed_children)[
                    : self.max_sitemaps
                ]
                logger.info(
                    "[%s] Sitemap index contains %s sitemaps", store.name, len(child_sitemaps)
                )

                for child_url in child_sitemaps:
                    child_content = await self._fetch_sitemap(child_url)
                    if child_content and not self._is_sitemap_index(child_content):
                        self._collect(child_content, all_page_urls, lastmods)
            else:
                self._collect(content, all_page_urls, lastmods)

            break

        if not all_page_urls:
            detail = "; ".join(self._fail_notes) or "sitemap found but it lists no URLs"
            logger.info("[%s] No URLs found in sitemaps (%s)", store.name, detail)
            return []

        listed = len(all_page_urls)
        sitemap_sample = all_page_urls[0] if all_page_urls else ""
        all_page_urls = [u for u in all_page_urls if store.is_own_site(u)]
        if listed and not all_page_urls:
            logger.warning(
                "[%s] All %s sitemap URLs are on other domains than %s; "
                "add the domain to extra_domains (first URL: %s)",
                store.name,
                listed,
                ", ".join((store.domain, *store.extra_domains)),
                sitemap_sample,
            )
        logger.info("[%s] Found %s total URLs in sitemap", store.name, len(all_page_urls))

        classifier = URLClassifier(
            extra_category_patterns=store.extra_category_patterns,
            extra_exclude_patterns=store.extra_exclude_patterns,
            max_path_depth=store.max_path_depth,
        )
        category_urls = classifier.filter_category_urls(all_page_urls, store.homepage)
        logger.info(
            "[%s] Rejected %s sitemap URLs as product pages",
            store.name,
            classifier.product_rejected,
        )

        discovered = [
            DiscoveredURL(
                url=url,
                store_name=store.name,
                discovery_method="sitemap",
                lastmod=lastmods.get(url),
            )
            for url in category_urls
        ]

        logger.info("[%s] Sitemap discovery found %s category URLs", store.name, len(discovered))
        return discovered
