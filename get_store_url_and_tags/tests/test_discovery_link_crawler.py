"""Tests for discovery.link_crawler."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from get_store_url_and_tags.discovery.link_crawler import LinkCrawlerDiscovery
from get_store_url_and_tags.models.store import StoreDefinition


def test_link_crawler_name() -> None:
    crawler = LinkCrawlerDiscovery(max_depth=2)
    assert crawler.name == "link_crawler"


def test_store_own_site_rules() -> None:
    store = StoreDefinition(name="T", homepage="https://www.ae.com", domain="ae.com")
    assert store.is_own_site("https://www.ae.com/a") is True
    assert store.is_own_site("https://mae.com/a") is False
    assert store.is_own_site("https://ae.com.evil.net/a") is False


def test_store_extra_domains_allowed() -> None:
    store = StoreDefinition(
        name="R",
        homepage="https://www.reformation.com",
        domain="reformation.com",
        extra_domains=["thereformation.com"],
    )
    assert store.is_own_site("https://www.thereformation.com/a") is True


@pytest.mark.asyncio
async def test_link_crawler_discover_mocked() -> None:
    store = StoreDefinition(
        name="TestStore",
        homepage="https://www.teststore.com",
        domain="teststore.com",
    )
    crawler = LinkCrawlerDiscovery(max_depth=1)
    mock_page = MagicMock()
    mock_page.goto = AsyncMock()
    mock_page.add_init_script = AsyncMock()
    mock_page.query_selector_all = AsyncMock(return_value=[])
    mock_page.content = AsyncMock(return_value="<html></html>")
    mock_page.context = MagicMock()
    mock_page.context.close = AsyncMock()
    mock_context = MagicMock()
    mock_context.close = AsyncMock()
    mock_context.new_page = AsyncMock(return_value=mock_page)
    mock_context.__aenter__ = AsyncMock(return_value=mock_context)
    mock_context.__aexit__ = AsyncMock(return_value=None)
    mock_browser = MagicMock()
    mock_browser.new_context = AsyncMock(return_value=mock_context)
    mock_browser.is_connected = MagicMock(return_value=True)
    with patch.object(
        crawler.pool, "_get_browser", new_callable=AsyncMock, return_value=mock_browser
    ):
        with patch.object(crawler.rate_limiter, "acquire", new_callable=AsyncMock):
            with patch.object(
                crawler.robots_checker, "is_allowed", new_callable=AsyncMock, return_value=True
            ):
                result = await crawler.discover(store)
    assert isinstance(result, list)
    await crawler.close()
