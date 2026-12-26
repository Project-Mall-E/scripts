"""Tests for scraping.scrapers.garage: prices, links, dropped cards, paging and the URL list."""

import re
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest
from bs4 import BeautifulSoup
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from get_store_url_and_tags.config import load_config
from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.scraping.scrapers.garage import PRICE_PLACEHOLDER, SHOW_MORE
from get_store_url_and_tags.tagging.normalizer import TagNormalizer
from get_store_url_and_tags.tagging.rules import TagExtractor

TOPS = "https://www.garageclothing.com/us/g/clothing/tops/"

# The path and query rules of garageclothing.com/robots.txt (2026-12-25) a listing URL could break.
DISALLOWED = re.compile(r"/on/demandware\.store/|srule=|pmax|pmin|q=|/null|/none|/404")


def _tile(name: str, price: str | None, href: str | None, was: str | None = None) -> str:
    link = f'href="{href}"' if href else ""
    current = f'<p data-testid="product-price">{price}</p>' if price else ""
    struck = f'<s data-testid="product-discount-price">{was}</s>' if was else ""
    return f"""
    <div data-testid="sf-product-tile-1"><a data-testid="product-tile" {link}>
      <img src="https://dam.dynamiteclothing.com/asset/{name.replace(" ", "-")}.jpg">
      <h2 data-testid="product-name">{name}</h2>{current}{struck}
    </a></div>"""


def _soup(*tiles: str) -> BeautifulSoup:
    return BeautifulSoup("".join(tiles), "html.parser")


def _scraper():
    return get_scraper_for_store("Garage")


def test_marked_down_tile_has_the_current_and_the_original_price() -> None:
    soup = _soup(_tile("Mesh Top", "$24.50", "/us/p/mesh-top/1.html", was="$59.95"))
    [product] = _scraper().parse_html(soup, ["Tops"])

    assert product.price == "$59.95 $24.50"
    assert product.price_amount == Decimal("24.50")
    assert product.original_price_amount == Decimal("59.95")


def test_full_price_tile_has_link_image_and_no_original_price() -> None:
    [product] = _scraper().parse_html(
        _soup(_tile("Lace Top", "$54.95", "/us/p/lace-top/2.html")), ["Tops"]
    )

    assert product.price_amount == Decimal("54.95")
    assert product.original_price_amount is None
    assert product.item_link == "https://www.garageclothing.com/us/p/lace-top/2.html"
    assert product.item_image_links == ["https://dam.dynamiteclothing.com/asset/Lace-Top.jpg"]


def test_tile_with_no_price_or_no_link_is_dropped() -> None:
    scraper = _scraper()
    soup = _soup(
        _tile("Whole Top", "$20.00", "/us/p/whole/3.html"),
        _tile("No Price Top", None, "/us/p/no-price/4.html", was="$31.00"),
        _tile("No Link Top", "$22.00", None),
    )
    kept = scraper._drop_incomplete(scraper.parse_html(soup, []), TOPS)

    assert [p.item_name for p in kept] == ["Whole Top"]
    assert scraper.cards_dropped == 2


def _carousel() -> str:
    tile = _tile("Trending Bra", "$39.95", "/us/p/trending-bra/9.html")
    tile = tile.replace("sf-product-tile-1", "GDIProductTileBlock")
    return f'<div data-testid="low-results-content">{tile}</div>'


def test_trending_carousel_on_a_small_category_is_not_read() -> None:
    soup = _soup(_tile("Real Bodysuit", "$34.95", "/us/p/real/5.html"), _carousel())

    assert [p.item_name for p in _scraper().parse_html(soup, [])] == ["Real Bodysuit"]
    assert _scraper().is_normal_end(soup) is False


def test_empty_category_with_a_carousel_gives_no_products_and_is_a_normal_end() -> None:
    soup = _soup('<div data-testid="sf-product-empty-list-page"></div>', _carousel())

    assert _scraper().parse_html(soup, []) == []
    assert _scraper().is_normal_end(soup) is True


def _page(buttons: int = 1, disabled: bool = False, grows: bool = True):
    button = MagicMock()
    button.first = button
    button.count = AsyncMock(return_value=buttons)
    button.is_disabled = AsyncMock(return_value=disabled)
    button.scroll_into_view_if_needed = AsyncMock()
    button.click = AsyncMock()
    tiles = MagicMock(count=AsyncMock(return_value=36))
    page = MagicMock()
    page.locator = lambda selector: button if selector == SHOW_MORE else tiles
    page.wait_for_function = AsyncMock(
        side_effect=None if grows else PlaywrightTimeoutError("no new tiles")
    )
    return page, button


async def test_load_more_clicks_the_button_and_waits_for_more_tiles() -> None:
    page, button = _page()

    assert await _scraper().load_more(page) is True
    button.click.assert_awaited_once()
    assert page.wait_for_function.await_args.kwargs["arg"][1] == 36


@pytest.mark.parametrize("state", [{"buttons": 0}, {"disabled": True}])
async def test_load_more_stops_on_the_last_page(state) -> None:
    page, button = _page(**state)

    assert await _scraper().load_more(page) is False
    button.click.assert_not_awaited()


async def test_load_more_stops_when_no_tile_is_added() -> None:
    page, _ = _page(grows=False)

    assert await _scraper().load_more(page) is False


async def test_settling_waits_for_the_price_placeholders_and_survives_a_timeout(caplog) -> None:
    page, _ = _page()
    await _scraper().wait_until_settled(page)
    assert page.wait_for_function.await_args.kwargs["arg"] == PRICE_PLACEHOLDER

    page, _ = _page(grows=False)
    with caplog.at_level("WARNING"):
        await _scraper().wait_until_settled(page)
    assert "Prices were still loading" in caplog.text


def test_listed_categories_are_tagged_allowed_and_inside_the_daily_budget() -> None:
    config = load_config()
    store = next(s for s in config.stores if s.name == "Garage")
    extractor, normalizer = TagExtractor(), TagNormalizer()

    assert store.discovery_strategy == "seed"
    assert store.headless is False
    assert len(set(store.seed_urls)) == len(store.seed_urls)
    assert len(store.seed_urls) * store.max_pages <= config.settings.daily_page_budget
    for url in store.seed_urls:
        assert not DISALLOWED.search(url), url
        tags = normalizer.normalize(extractor.extract(url=url))
        assert tags and "Sale" not in tags and "Trending" not in tags, url
