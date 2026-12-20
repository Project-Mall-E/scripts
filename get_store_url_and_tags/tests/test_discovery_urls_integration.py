"""Link joining and domain checks in discovery strategies."""

from unittest.mock import AsyncMock, MagicMock

from get_store_url_and_tags.discovery.link_crawler import LinkCrawlerDiscovery
from get_store_url_and_tags.discovery.navigation import NavigationDiscovery
from get_store_url_and_tags.models.store import StoreDefinition

STORE = StoreDefinition(name="T", homepage="https://www.ae.com/us/", domain="ae.com")


def _element(href: str, text: str = "x") -> MagicMock:
    el = MagicMock()
    el.get_attribute = AsyncMock(return_value=href)
    el.inner_text = AsyncMock(return_value=text)
    return el


def _page(hrefs: list[str]) -> MagicMock:
    page = MagicMock()
    page.query_selector_all = AsyncMock(return_value=[_element(h) for h in hrefs])
    return page


HREFS = [
    "/women/jeans",
    "men/shirts",
    "//cdn.x.com/a",
    "https://mae.com/women",
    "https://shop.ae.com/sale#top",
    "mailto:a@b.com",
    "#top",
]


async def test_link_crawler_extract_links_resolves_and_filters() -> None:
    links = await LinkCrawlerDiscovery(max_depth=1)._extract_links(_page(HREFS), STORE)
    assert [link["url"] for link in links] == [
        "https://www.ae.com/women/jeans",
        "https://www.ae.com/us/men/shirts",
        "https://shop.ae.com/sale",
    ]


async def test_navigation_extract_nav_links_resolves_and_filters() -> None:
    links = await NavigationDiscovery()._extract_nav_links(_page(HREFS), STORE)
    assert [link["url"] for link in links] == [
        "https://www.ae.com/women/jeans",
        "https://www.ae.com/us/men/shirts",
        "https://shop.ae.com/sale#top",
    ]
