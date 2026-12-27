"""Tests for scraping.scrapers.vuori: prices, links, images, gender, paging and the config entry."""

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from bs4 import BeautifulSoup
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from get_store_url_and_tags.config import load_config
from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.scraping.scrapers.vuori import (
    GRID_CARD,
    MENS_PAGES,
    POPUP_CLOSE,
    SHOW_MORE,
)
from get_store_url_and_tags.tagging.normalizer import TagNormalizer
from get_store_url_and_tags.tagging.rules import TagExtractor

PANTS = "https://vuoriclothing.com/collections/womens-pants"
CONFIG = Path(__file__).parent.parent / "config" / "stores.json"


def _card(name: str, price: str, was: str | None = None) -> str:
    slug = name.lower().replace(" ", "-")
    label = f"was {was}, now {price}" if was else price
    return f"""
    <div data-testid="productCard">
      <a aria-label="{name}, Black. Color: Black, 2 colors available. {label}. Press Enter to show quick view"
         href="/products/{slug}-black?queryId=abc&amp;collection=womens-pants">
        <img data-product-name="{name}" src="https://cdn.shopify.com/files/{slug}.png?v=7&amp;width=100&amp;height=125&amp;crop=center">
      </a>
    </div>"""


def _html(*cards: str, more: bool = False) -> str:
    button = "<button>Show More</button>" if more else ""
    return f'<div data-testid="Plp-ConnectedProductRow">{"".join(cards)}{button}</div>'


def _scraper():
    return get_scraper_for_store("Vuori")


def _parse(html: str):
    return _scraper().parse_html(BeautifulSoup(html, "html.parser"), ["T"])


def test_marked_down_card_has_the_current_and_the_original_price() -> None:
    [product] = _parse(_html(_card("Sale Pant", "$94", was="$118")))

    assert product.price_amount == Decimal("94")
    assert product.original_price_amount == Decimal("118")
    assert product.currency == "USD"


def test_full_price_card_has_no_original_price() -> None:
    [product] = _parse(_html(_card("New Pant", "$110")))

    assert product.price == "$110"
    assert product.price_amount == Decimal("110")
    assert product.original_price_amount is None


def test_link_has_no_query_and_the_image_has_a_phone_size() -> None:
    [product] = _parse(_html(_card("Flare Pant", "$98")))

    assert product.item_link == "https://vuoriclothing.com/products/flare-pant-black"
    assert product.item_image_links == [
        "https://cdn.shopify.com/files/flare-pant.png?v=7&width=1080&height=1350&crop=center"
    ]


def test_cards_outside_the_grid_are_not_read() -> None:
    html = _html(_card("Grid Pant", "$98")) + _card("Carousel Pick", "$9")

    assert [p.item_name for p in _parse(html)] == ["Grid Pant"]


class _Locator:
    def __init__(self, page, selector: str):
        self.page, self.selector = page, selector
        self.first = self

    async def count(self) -> int:
        if self.selector == SHOW_MORE:
            return int(self.page.shown < len(self.page.batches))
        if self.selector == POPUP_CLOSE:
            return int(self.page.popup)
        assert self.selector == GRID_CARD
        return len(self.page.cards())

    async def is_visible(self) -> bool:
        return self.page.popup

    async def click(self, **kwargs) -> None:
        if self.selector == POPUP_CLOSE:
            self.page.popup = False
            return
        assert self.selector == SHOW_MORE
        if self.page.popup or self.page.covered:
            raise PlaywrightTimeoutError("another element intercepts pointer events")
        self.page.shown += 1


class _Page:
    """A category page whose "Show More" button adds the next batch of cards."""

    def __init__(self, *batches: list[str], popup: bool = False, covered: bool = False):
        self.batches, self.popup, self.covered, self.shown = batches, popup, covered, 1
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


async def _scrape(page: _Page, url: str = PANTS, max_pages: int = 5):
    return await _scraper().scrape(
        page,
        url,
        ["T"],
        page_wait_seconds=0,
        scroll_delay_seconds=0,
        scroll_count=0,
        max_pages=max_pages,
    )


def _batches() -> list[list[str]]:
    return [
        [_card("One", "$1"), _card("Two", "$2")],
        [_card("Three", "$3")],
        [_card("Four", "$4")],
    ]


async def test_paging_loads_the_next_products_and_stops_when_the_button_is_gone() -> None:
    page = _Page(*_batches())

    assert [p.item_name for p in await _scrape(page)] == ["One", "Two", "Three", "Four"]
    assert page.shown == 3


async def test_paging_stops_at_max_pages() -> None:
    products = await _scrape(_Page(*_batches()), max_pages=2)

    assert [p.item_name for p in products] == ["One", "Two", "Three"]


async def test_the_sign_up_popup_is_closed_before_the_click() -> None:
    page = _Page(*_batches(), popup=True)

    assert await _scraper().load_more(page) is True
    assert page.popup is False and page.shown == 2


async def test_load_more_gives_up_when_the_button_cannot_be_clicked() -> None:
    assert await _scraper().load_more(_Page(*_batches(), covered=True)) is False


async def test_a_mens_page_without_a_gender_in_its_address_gets_the_mens_tag() -> None:
    url = "https://vuoriclothing.com/collections/shorts"
    [product] = await _scrape(_Page([_card("Short", "$68")]), url=url)

    assert product.tags == ["Mens", "T"]
    assert product.categories == [{"url": url, "tags": ["Mens", "T"]}]


async def test_other_pages_keep_their_own_tags() -> None:
    [product] = await _scrape(_Page([_card("Pant", "$98")]))

    assert product.tags == ["T"]


def test_every_listed_page_gets_a_clothing_type_and_one_gender() -> None:
    store = next(s for s in load_config(CONFIG).stores if s.name == "Vuori")
    extractor, normalizer = TagExtractor(), TagNormalizer()
    for url in store.category_allow_list:
        tags = set(normalizer.normalize(extractor.extract(url=url)))
        slug = url.rsplit("/", 1)[-1]
        genders = tags & {"Womens", "Mens"}
        assert tags - {"Womens", "Mens", "Activewear", "Casual"}, url
        assert len(genders | ({"Mens"} if slug in MENS_PAGES else set())) == 1, url
    assert MENS_PAGES <= {u.rsplit("/", 1)[-1] for u in store.category_allow_list}
