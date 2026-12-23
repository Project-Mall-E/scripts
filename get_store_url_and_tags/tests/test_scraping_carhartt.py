"""Carhartt: card parsing of a saved category page and the "See N more" paging button."""

from decimal import Decimal
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store

FIXTURE = Path(__file__).parent / "fixtures" / "carhartt" / "c-outerwear.html"


def _photo(sku: str) -> str:
    return f"https://imgcdn.test/is/image/Carhartt/{sku}_BRN?$pdp-primary-image-static$"


def _card(sku: str, name: str, price: str, badges: str = "") -> str:
    return (
        '<car-product-grid-item class="car-product-grid-item"><div class="product-grid-item">'
        f'<a class="cx-product-image-container" href="/product/{sku}/slug">'
        f'{badges}<img src="{_photo(sku)}"></a>'
        f'<div class="info-container"><a class="product-name product-name-link" '
        f'href="/product/{sku}/slug"><h2 class="product-name-label">{name}</h2></a>'
        f'<div class="product-price"><span class="price-range">{price}</span></div>'
        "</div></div></car-product-grid-item>"
    )


def _parse(html: str):
    return get_scraper_for_store("Carhartt").parse_html(
        BeautifulSoup(html, "html.parser"), ["jackets"]
    )


def test_fixture_page_has_24_products_and_a_known_one():
    products = _parse(FIXTURE.read_text())
    assert len(products) == 24
    jac = next(
        p
        for p in products
        if p.item_link.endswith("/product/106673/iconic-j140-firm-duck-active-jac")
    )
    assert jac.item_name == "Iconic J140 Firm Duck Active Jac"
    assert jac.store == "Carhartt"
    assert jac.price_amount == Decimal("129.99")  # "$129.99 — $139.99": the lower amount
    assert jac.item_link.startswith("https://www.carhartt.com/product/")
    assert len(jac.item_image_links) == 1


def test_every_fixture_product_has_name_price_link_and_image():
    for p in _parse(FIXTURE.read_text()):
        assert p.item_name and p.item_link and p.price_amount is not None
        # One photo each, and the one that belongs to this product.
        (url,) = p.item_image_links
        assert "$pdp-primary-image-static$" in url
        assert f"/{p.item_link.split('/product/')[1].split('/')[0]}_" in url


@pytest.mark.parametrize(
    "badge",
    [
        "https://imgcdn.test/is/image/Carhartt/UPF50",
        "https://imgcdn.test/is/image/Carhartt/ProductBadge_LightRain",
        "https://s7d9.test/is/image/Carhartt/Rain_Defender_Badge?fmt=png-alpha&wid=125",
        "https://imgcdn.test/is/image/Carhartt/Badge%20Nobody%20Has%20Seen",
    ],
)
def test_only_the_photo_is_saved_from_a_card_with_a_badge_before_it(badge: str) -> None:
    (product,) = _parse(_card("444", "Badged", "$50.00", badges=f'<img src="{badge}">'))
    assert product.item_image_links == [_photo("444")]


def test_card_without_a_badge_keeps_its_photo() -> None:
    (product,) = _parse(_card("555", "Plain", "$50.00"))
    assert product.item_image_links == [_photo("555")]


def test_card_without_price_is_dropped_by_scrape_rule():
    html = _card("111", "Has price", "$50.00") + _card("222", "No price", "")
    scraper = get_scraper_for_store("Carhartt")
    parsed = scraper.parse_html(BeautifulSoup(html, "html.parser"), [])
    kept = scraper._drop_incomplete(parsed, "https://www.carhartt.com/c/x")
    assert [p.item_name for p in kept] == ["Has price"]


def test_card_without_link_is_dropped_by_scrape_rule():
    html = _card("111", "Has link", "$50.00").replace(
        'href="/product/111/slug"', 'data-x="1"'
    ) + _card("333", "Linked", "$60.00")
    scraper = get_scraper_for_store("Carhartt")
    parsed = scraper.parse_html(BeautifulSoup(html, "html.parser"), [])
    assert [p.item_name for p in scraper._drop_incomplete(parsed, "u")] == ["Linked"]


class _Locator:
    def __init__(self, count: int, visible: bool = True):
        self._count, self._visible, self.clicked = count, visible, False

    @property
    def first(self):
        return self

    async def count(self):
        return self._count

    async def is_visible(self):
        return self._visible

    async def scroll_into_view_if_needed(self):
        pass

    async def dispatch_event(self, name):
        self.clicked = name == "click"


class _Page:
    def __init__(self, button: _Locator, cards: _Locator):
        self.button, self.cards, self.waited = button, cards, False

    def locator(self, selector):
        return self.button if "show-more" in selector else self.cards

    async def wait_for_function(self, script, arg=None, **_options):
        self.waited = arg[1] == 24


def test_load_more_clicks_see_more_and_waits_for_more_cards():
    import asyncio

    button, page = _Locator(1), None
    page = _Page(button, _Locator(24))
    assert asyncio.run(get_scraper_for_store("Carhartt").load_more(page)) is True
    assert button.clicked and page.waited


def test_load_more_stops_when_no_button():
    import asyncio

    page = _Page(_Locator(0), _Locator(24))
    assert asyncio.run(get_scraper_for_store("Carhartt").load_more(page)) is False


def test_carhartt_sale_card_saves_old_then_new_price_without_labels() -> None:
    html = """
    <div class="car-product-grid-item">
      <span class="product-name-label">Coat</span>
      <div class="price-range-container">
        <div class="strike-through"><span class="accessible-text">Original Price:</span>
          <span class="price-range"> $179.99 — $189.99 </span></div>
        <div class="product-price"><span class="accessible-text">Now: </span>
          <span class="price-range with-strike"> $107.99 — $169.99 </span></div>
      </div>
      <a class="product-name-link" href="/p/coat">Coat</a>
    </div>
    """
    (product,) = get_scraper_for_store("Carhartt").parse_html(
        BeautifulSoup(html, "html.parser"), []
    )
    assert product.price == "$179.99 — $189.99 $107.99 — $169.99"
    assert str(product.price_amount) == "107.99"
    assert str(product.original_price_amount) == "179.99"
