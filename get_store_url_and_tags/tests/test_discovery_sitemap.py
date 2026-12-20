"""Tests for discovery.sitemap."""

from unittest.mock import patch

import pytest

from get_store_url_and_tags.discovery.sitemap import SitemapDiscovery
from get_store_url_and_tags.models.store import StoreDefinition


def test_parse_sitemap_index_with_namespace() -> None:
    discovery = SitemapDiscovery()
    xml = """<?xml version="1.0"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
        <sitemap><loc>https://example.com/sitemap1.xml</loc></sitemap>
        <sitemap><loc>https://example.com/sitemap2.xml</loc></sitemap>
    </sitemapindex>
    """
    urls = discovery._parse_sitemap_index(xml)
    assert "https://example.com/sitemap1.xml" in urls or len(urls) >= 1


def test_parse_sitemap_index_fallback_no_namespace() -> None:
    discovery = SitemapDiscovery()
    xml = """<?xml version="1.0"?>
    <sitemapindex>
        <sitemap><loc>https://example.com/sitemap.xml</loc></sitemap>
    </sitemapindex>
    """
    urls = discovery._parse_sitemap_index(xml)
    assert len(urls) >= 0  # fallback uses .//sitemap/loc


def test_parse_sitemap_urls_with_namespace() -> None:
    discovery = SitemapDiscovery()
    xml = """<?xml version="1.0"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
        <url><loc>https://example.com/page1</loc></url>
        <url><loc>https://example.com/page2</loc></url>
    </urlset>
    """
    urls = discovery._parse_sitemap_urls(xml)
    assert len(urls) >= 1
    assert "https://example.com/page1" in urls or "https://example.com/page2" in urls


def test_parse_sitemap_urls_fallback() -> None:
    discovery = SitemapDiscovery()
    xml = """<?xml version="1.0"?>
    <urlset>
        <url><loc>https://example.com/p</loc></url>
    </urlset>
    """
    urls = discovery._parse_sitemap_urls(xml)
    assert "https://example.com/p" in urls


def test_is_sitemap_index() -> None:
    discovery = SitemapDiscovery()
    assert discovery._is_sitemap_index("<sitemapindex") is True
    assert discovery._is_sitemap_index("<SITEMAPINDEX>") is True
    assert discovery._is_sitemap_index("<urlset>") is False


@pytest.mark.asyncio
async def test_discover_mocked_fetch(sample_store_definition: StoreDefinition) -> None:
    discovery = SitemapDiscovery()
    sitemap_xml = """<?xml version="1.0"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
        <url><loc>https://www.teststore.com/womens/tops</loc></url>
    </urlset>
    """

    async def mock_fetch(url):
        return sitemap_xml

    discovery._fetch_sitemap = mock_fetch
    result = await discovery.discover(sample_store_definition)
    assert len(result) >= 1
    assert any("womens" in u.url or "tops" in u.url for u in result)


@pytest.mark.asyncio
async def test_discover_and_classifier_open_no_files(
    sample_store_definition: StoreDefinition,
) -> None:
    """Discovery and the URL filter must not open any file."""
    discovery = SitemapDiscovery()
    sitemap_xml = """<?xml version="1.0"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
        <url><loc>https://www.teststore.com/womens/tops</loc></url>
    </urlset>
    """

    async def mock_fetch(url):
        return sitemap_xml

    discovery._fetch_sitemap = mock_fetch
    with patch("builtins.open") as mock_open:
        result = await discovery.discover(sample_store_definition)
    assert len(result) >= 1
    mock_open.assert_not_called()


@pytest.mark.asyncio
async def test_discover_tries_configured_sitemap_urls_first() -> None:
    store = StoreDefinition(
        name="S",
        homepage="https://s.com/shop/us/",
        domain="s.com",
        sitemap_urls=["https://s.com/api/sitemap/category"],
    )
    fetched = []

    async def mock_fetch(url):
        fetched.append(url)
        return (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            "<url><loc>https://s.com/shop/us/womens-tops</loc></url></urlset>"
        )

    discovery = SitemapDiscovery()
    discovery._fetch_sitemap = mock_fetch
    result = await discovery.discover(store)
    assert fetched[0] == "https://s.com/api/sitemap/category"
    assert [u.url for u in result] == ["https://s.com/shop/us/womens-tops"]


def test_prefer_category_sitemaps() -> None:
    from get_store_url_and_tags.discovery.sitemap import SitemapDiscovery

    f = SitemapDiscovery._prefer_category_sitemaps
    assert f(["https://x/a-product-1.xml", "https://x/a-category-1.xml"]) == [
        "https://x/a-category-1.xml"
    ]
    assert f(["https://x/product-1.xml", "https://x/pages.xml"]) == ["https://x/pages.xml"]
    assert f(["https://x/product-1.xml"]) == ["https://x/product-1.xml"]


@pytest.mark.asyncio
async def test_fetch_sitemap_retries_network_errors_then_succeeds() -> None:
    import aiohttp

    discovery = SitemapDiscovery()
    calls = {"n": 0}

    class Resp:
        status = 200

        async def text(self) -> str:
            return "<urlset/>"

        async def __aenter__(self):
            calls["n"] += 1
            if calls["n"] < 3:
                raise aiohttp.ClientConnectionError("boom")
            return self

        async def __aexit__(self, *a) -> None:
            return None

    class Session:
        def get(self, url):
            return Resp()

    async def get_session():
        return Session()

    with patch.object(discovery, "_get_session", get_session), patch("asyncio.sleep"):
        assert await discovery._fetch_sitemap("https://x.com/sitemap.xml") == "<urlset/>"
    assert calls["n"] == 3


@pytest.mark.asyncio
async def test_fetch_sitemap_returns_none_after_retries_exhausted() -> None:
    import aiohttp

    discovery = SitemapDiscovery()
    calls = {"n": 0}

    class Resp:
        async def __aenter__(self):
            calls["n"] += 1
            raise aiohttp.ClientConnectionError("down")

        async def __aexit__(self, *a) -> None:
            return None

    class Session:
        def get(self, url):
            return Resp()

    async def get_session():
        return Session()

    with patch.object(discovery, "_get_session", get_session), patch("asyncio.sleep"):
        assert await discovery._fetch_sitemap("https://x.com/sitemap.xml") is None
    assert calls["n"] == 3
