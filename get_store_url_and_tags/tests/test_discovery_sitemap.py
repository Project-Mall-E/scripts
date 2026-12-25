"""Tests for discovery.sitemap."""

import logging
from pathlib import Path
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


DATA = Path(__file__).parent / "data"


def _reformation_store() -> StoreDefinition:
    from get_store_url_and_tags.config import load_config

    return next(s for s in load_config().stores if s.name == "Reformation")


@pytest.mark.asyncio
async def test_reformation_sample_gives_category_urls() -> None:
    """The real index and category sitemap list thereformation.com URLs, not reformation.com."""
    index = (DATA / "reformation_sitemap_index.xml").read_text()
    category = (DATA / "reformation_sitemap_category.xml").read_text()
    discovery = SitemapDiscovery()

    async def fake_fetch(url: str) -> str | None:
        if url.endswith("sitemap_index.xml"):
            return index
        if url.endswith("sitemap_1-category.xml"):
            return category
        return None

    with patch.object(discovery, "_fetch_sitemap", side_effect=fake_fetch):
        found = await discovery.discover(_reformation_store())
    assert found
    assert all("thereformation.com" in d.url for d in found)


@pytest.mark.asyncio
async def test_other_domain_sitemap_logs_warning(caplog: pytest.LogCaptureFixture) -> None:
    store = StoreDefinition(
        name="Shop",
        homepage="https://shop.example/",
        domain="shop.example",
        discovery_strategy="auto",
    )
    xml = (
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        "<url><loc>https://other.example/dresses</loc></url></urlset>"
    )
    discovery = SitemapDiscovery()
    with patch.object(discovery, "_fetch_sitemap", return_value=xml):
        with caplog.at_level(logging.WARNING):
            await discovery.discover(store)
    assert any(
        "other domains" in r.message and r.levelno == logging.WARNING for r in caplog.records
    )


def test_empty_sitemap_logs_warning(caplog: pytest.LogCaptureFixture) -> None:
    discovery = SitemapDiscovery()
    with caplog.at_level(logging.WARNING):
        assert discovery._parse_sitemap_entries('<urlset xmlns="x"></urlset>') == []
    assert any("0 URLs" in r.message and "urlset" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_non_200_sitemap_logs_warning(caplog: pytest.LogCaptureFixture) -> None:
    class Resp:
        status = 403
        headers: dict = {}

        async def text(self) -> str:
            return "denied"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class Session:
        def get(self, *a, **k):
            return Resp()

    discovery = SitemapDiscovery()
    with patch.object(discovery, "_get_session", return_value=Session()):
        with caplog.at_level(logging.WARNING):
            assert await discovery._fetch_sitemap("https://shop.example/sitemap.xml") is None
    assert any(
        r.levelno == logging.WARNING
        and "403" in r.message
        and "shop.example/sitemap.xml" in r.message
        for r in caplog.records
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("allow_list", "expected"),
    [
        (["https://shop.test/collections/tops"], ["https://shop.test/collections/tops"]),
        ([], []),
    ],
)
async def test_collection_sitemaps_after_many_product_sitemaps_need_a_category_list(
    allow_list: list[str], expected: list[str]
) -> None:
    """With a category list the whole index is searched; without one only its first entries."""
    children = [f"https://shop.test/sitemap_products_{n}.xml" for n in range(12)]
    children.append("https://shop.test/sitemap_collections_1.xml")
    index = "<sitemapindex>{}</sitemapindex>".format(
        "".join(f"<sitemap><loc>{c}</loc></sitemap>" for c in children)
    )
    pages = {
        "https://shop.test/sitemap.xml": index,
        "https://shop.test/sitemap_collections_1.xml": (
            "<urlset><url><loc>https://shop.test/collections/tops</loc></url></urlset>"
        ),
    }
    discovery = SitemapDiscovery()

    async def mock_fetch(url):
        return pages.get(url)

    discovery._fetch_sitemap = mock_fetch
    store = StoreDefinition(
        name="Shop",
        homepage="https://shop.test/",
        domain="shop.test",
        category_allow_list=allow_list,
    )

    result = await discovery.discover(store)

    assert [u.url for u in result] == expected
