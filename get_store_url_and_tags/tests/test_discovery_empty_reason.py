"""The reason a discovery strategy found nothing is logged: block, bot check or no links."""

import logging
from unittest.mock import AsyncMock, MagicMock

from get_store_url_and_tags.utils.crawl_guard import block_reason, empty_result_reason

DATADOME_BODY = '<script src="https://ct.captcha-delivery.com/i.js"></script>'


def test_block_reason_names_datadome_marker_on_403() -> None:
    reason = block_reason(403, "shop.example", DATADOME_BODY)
    assert reason is not None
    assert "HTTP 403" in reason
    assert "captcha-delivery.com" in reason


def test_block_reason_flags_challenge_body_on_200() -> None:
    reason = block_reason(200, "shop.example", DATADOME_BODY)
    assert reason is not None and "bot check" in reason


def test_block_reason_none_for_normal_page() -> None:
    assert block_reason(200, "Shop", "<html><a href='/x'>x</a></html>") is None


def test_empty_result_reason_cases() -> None:
    assert "blocked" in empty_result_reason(403, "t", DATADOME_BODY, 0)
    assert "page has no links" in empty_result_reason(200, "Home", "<html></html>", 0)
    assert "none look like categories" in empty_result_reason(200, "Home", "<html></html>", 7)


async def test_sitemap_logs_block_reason(caplog) -> None:
    from get_store_url_and_tags.discovery.sitemap import SitemapDiscovery
    from get_store_url_and_tags.models.store import StoreDefinition

    response = MagicMock(status=403)
    response.text = AsyncMock(return_value=DATADOME_BODY)
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=response)
    ctx.__aexit__ = AsyncMock(return_value=None)
    session = MagicMock()
    session.get = MagicMock(return_value=ctx)
    discovery = SitemapDiscovery()
    discovery._get_session = AsyncMock(return_value=session)
    store = StoreDefinition(
        name="Blocked", homepage="https://www.blocked.test/", domain="blocked.test"
    )
    with caplog.at_level(logging.INFO):
        result = await discovery.discover(store)
    assert result == []
    assert "No URLs found in sitemaps" in caplog.text
    assert "HTTP 403" in caplog.text and "captcha-delivery.com" in caplog.text


async def test_navigation_logs_status_title_and_bot_check(caplog) -> None:
    from get_store_url_and_tags.discovery.navigation import NavigationDiscovery
    from get_store_url_and_tags.models.store import StoreDefinition

    page = MagicMock()
    page.title = AsyncMock(return_value="blocked.test")
    page.content = AsyncMock(return_value=DATADOME_BODY)
    store = StoreDefinition(
        name="Blocked", homepage="https://www.blocked.test/", domain="blocked.test"
    )
    nav = NavigationDiscovery(headless=True)
    with caplog.at_level(logging.WARNING):
        await nav._log_empty_reason(page, MagicMock(status=403), store, 0)
    assert "HTTP 403" in caplog.text
    assert "'blocked.test'" in caplog.text
    assert "captcha-delivery.com" in caplog.text
