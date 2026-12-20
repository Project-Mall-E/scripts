import asyncio
import re
import xml.etree.ElementTree as ET
from urllib.parse import urlparse

import aiohttp

from ..filters.url_classifier import URLClassifier
from ..utils.crawl_guard import BLOCK_STATUSES, block_reason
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
        self, timeout: float = 30.0, max_sitemaps: int = 10, classifier: URLClassifier | None = None
    ):
        self.timeout = timeout
        self.max_sitemaps = max_sitemaps
        self.classifier = classifier or URLClassifier()
        self._session: aiohttp.ClientSession | None = None
        self._fail_notes: list[str] = []

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout),
                headers={"User-Agent": "ClothingAggregatorBot/1.0"},
            )
        return self._session

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()

    @retry_with_backoff(max_retries=2, exceptions=(aiohttp.ClientError, asyncio.TimeoutError))
    async def _fetch_sitemap_with_retry(self, url: str) -> str | None:
        """Fetch sitemap content; network errors propagate so the retry can run."""
        session = await self._get_session()
        async with session.get(url) as response:
            if response.status == 200:
                return await response.text()
            logger.debug("Sitemap not found at %s (status %s)", url, response.status)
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

            return urls[: self.max_sitemaps]
        except ET.ParseError as e:
            logger.warning("Failed to parse sitemap index: %s", e)
            return []

    def _parse_sitemap_urls(self, content: str) -> list[str]:
        """Parse sitemap XML to get page URLs."""
        try:
            root = ET.fromstring(content)
            urls = []

            for url_elem in root.findall(".//sm:url/sm:loc", SITEMAP_NAMESPACE):
                if url_elem.text:
                    urls.append(url_elem.text.strip())

            if not urls:
                for url_elem in root.findall(".//url/loc"):
                    if url_elem.text:
                        urls.append(url_elem.text.strip())

            return urls
        except ET.ParseError as e:
            logger.warning("Failed to parse sitemap: %s", e)
            return []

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

        all_page_urls = []
        self._fail_notes = []

        for sitemap_url in sitemap_urls_to_try:
            content = await self._fetch_sitemap(sitemap_url)
            if not content:
                continue

            logger.info("[%s] Found sitemap at %s", store.name, sitemap_url)

            if self._is_sitemap_index(content):
                child_sitemaps = self._prefer_category_sitemaps(self._parse_sitemap_index(content))
                logger.info(
                    "[%s] Sitemap index contains %s sitemaps", store.name, len(child_sitemaps)
                )

                for child_url in child_sitemaps:
                    child_content = await self._fetch_sitemap(child_url)
                    if child_content and not self._is_sitemap_index(child_content):
                        urls = self._parse_sitemap_urls(child_content)
                        all_page_urls.extend(urls)
            else:
                urls = self._parse_sitemap_urls(content)
                all_page_urls.extend(urls)

            break

        if not all_page_urls:
            detail = "; ".join(self._fail_notes) or "sitemap found but it lists no URLs"
            logger.info("[%s] No URLs found in sitemaps (%s)", store.name, detail)
            return []

        all_page_urls = [u for u in all_page_urls if store.is_own_site(u)]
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
            DiscoveredURL(url=url, store_name=store.name, discovery_method="sitemap")
            for url in category_urls
        ]

        logger.info("[%s] Sitemap discovery found %s category URLs", store.name, len(discovered))
        return discovered
