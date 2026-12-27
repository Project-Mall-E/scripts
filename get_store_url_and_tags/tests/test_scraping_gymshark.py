"""Tests for scraping.scrapers.gymshark: prices, links, images, which cards are read and paging."""

import asyncio
from decimal import Decimal
from types import SimpleNamespace

from bs4 import BeautifulSoup
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.scraping.scrapers.gymshark import GRID_CARD, LOAD_MORE

LEGGINGS = "https://www.gymshark.com/collections/leggings/womens"


def _card(name: str, price: str, was: str | None = None, href: str | None = None) -> str:
    slug = name.lower().replace(" ", "-")
    href = href or f"https://www.gymshark.com/products/{slug}"
    label = "Sale Price:" if was else "Regular Price:"
    compare = (
        f'<span class="product-price_compare-at-price__x1"><span class="sr-only">Regular Price:'
        f"</span> {was}</span>"
        if was
        else ""
    )
    return f"""
    <article data-testid="plp-productCard-{slug}">
      <a href="{href}">
        <img src="https://cdn.shopify.com/files/{slug}_3840x.jpg?v=1"
             srcset="https://cdn.shopify.com/files/{slug}_32x.jpg?v=1 32w">
      </a>
      <h4>{name}</h4>
      <span class="product-price_product-price__y2"><span class="sr-only">{label}</span> {price}</span>
      {compare}
    </article>"""


def _html(*cards: str, extra: str = "", more: bool = False) -> str:
    button = "<button>Load more</button>" if more else ""
    return (
        f'<div class="pagination_pagination__z3"><div data-product-grid="true">'
        f"{''.join(cards)}{extra}</div>{button}</div>"
    )


def _scraper():
    return get_scraper_for_store("Gymshark")


def _parse(*cards: str, extra: str = ""):
    return _scraper().parse_html(BeautifulSoup(_html(*cards, extra=extra), "html.parser"), ["T"])


def test_marked_down_card_has_the_current_and_the_original_price() -> None:
    [product] = _parse(_card("Sale Legging", "$27", was="$54"))

    assert product.price == "$54 $27"
    assert product.price_amount == Decimal("27")
    assert product.original_price_amount == Decimal("54")
    assert product.currency == "USD"


def test_full_price_card_has_no_original_price() -> None:
    [product] = _parse(_card("New Legging", "$38"))

    assert product.price == "$38"
    assert product.price_amount == Decimal("38")
    assert product.original_price_amount is None


def test_link_is_the_plain_product_url_and_the_image_has_a_phone_width() -> None:
    href = "/collections/leggings/womens/products/flare-legging?colour=black"
    [product] = _parse(_card("Flare Legging", "$40", href=href))

    assert product.item_link == "https://www.gymshark.com/products/flare-legging"
    assert product.item_image_links == ["https://cdn.shopify.com/files/flare-legging_1080x.jpg?v=1"]


def test_advert_and_carousel_cards_are_not_read() -> None:
    extra = (
        '<article data-testid="plp-advertCard-select"><h4>Advert</h4></article>'
        f"<div><ul><li>{_card('Carousel Pick', '$9')}</li></ul></div>"
    )

    assert [p.item_name for p in _parse(_card("Grid Legging", "$38"), extra=extra)] == [
        "Grid Legging"
    ]


def test_an_empty_category_is_a_normal_end() -> None:
    empty = BeautifulSoup('<div data-testid="plp-noResultsFound-read"></div>', "html.parser")

    assert _scraper().is_normal_end(empty) is True
    assert _scraper().is_normal_end(BeautifulSoup("<div></div>", "html.parser")) is False


class _Locator:
    def __init__(self, page, selector: str):
        self.page, self.selector = page, selector
        self.first = self

    async def count(self) -> int:
        if self.selector == LOAD_MORE:
            return int(self.page.shown < len(self.page.batches))
        assert self.selector == GRID_CARD
        return len(self.page.cards())

    async def scroll_into_view_if_needed(self) -> None:
        # The pagination block also holds the grid, so scrolling to it moves nothing.
        if self.selector == LOAD_MORE and self.page.grows:
            self.page.shown += 1


class _Page:
    """A category page that adds the next batch of cards when the "Load more" button scrolls into view."""

    def __init__(self, *batches: list[str], grows: bool = True):
        self.batches, self.grows, self.shown = batches, grows, 1
        self.mouse = SimpleNamespace(wheel=self._nothing)

    def cards(self) -> list[str]:
        return [card for batch in self.batches[: self.shown] for card in batch]

    async def _nothing(self, *args, **kwargs) -> None:
        return None

    async def goto(self, url, **kwargs):
        return SimpleNamespace(status=200)

    async def wait_for_selector(self, selector, **kwargs) -> None:
        return None

    async def wait_for_function(self, script, arg, **kwargs) -> None:
        if len(self.cards()) <= arg[1]:
            raise PlaywrightTimeoutError("no new card")

    async def content(self) -> str:
        return _html(*self.cards(), more=self.shown < len(self.batches))

    def locator(self, selector: str) -> _Locator:
        return _Locator(self, selector)


async def _scrape(page: _Page, max_pages: int = 5):
    return await _scraper().scrape(
        page,
        LEGGINGS,
        ["T"],
        page_wait_seconds=0,
        scroll_delay_seconds=0,
        scroll_count=0,
        max_pages=max_pages,
    )


def _batches() -> list[list[str]]:
    return [
        [_card("One", "$1"), _card("Two", "$2")],
        [_card("Three", "$3"), _card("One", "$1")],
        [_card("Four", "$4")],
    ]


async def test_paging_loads_the_next_products_once_each_and_stops_at_the_end() -> None:
    page = _Page(*_batches())

    assert [p.item_name for p in await _scrape(page)] == ["One", "Two", "Three", "Four"]
    assert page.shown == 3


async def test_paging_stops_at_max_pages() -> None:
    products = await _scrape(_Page(*_batches()), max_pages=2)

    assert [p.item_name for p in products] == ["One", "Two", "Three"]


async def test_load_more_gives_up_when_no_card_is_added() -> None:
    page = _Page(*_batches(), grows=False)

    assert await _scraper().load_more(page) is False


async def test_load_more_waits_for_the_upward_scroll_before_scrolling_back(monkeypatch) -> None:
    order: list[str] = []
    page = _Page(*_batches())

    async def wheel(x, y) -> None:
        order.append("wheel")

    async def sleep(seconds) -> None:
        order.append(f"sleep {seconds}")

    async def scroll(locator) -> None:
        order.append("scroll")
        page.shown += 1

    page.mouse = SimpleNamespace(wheel=wheel)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    monkeypatch.setattr(_Locator, "scroll_into_view_if_needed", scroll)

    assert await _scraper().load_more(page, 0.25) is True
    assert order == ["wheel", "sleep 0.25", "scroll"]
