"""Gap, Old Navy and Banana Republic parser and paging tests (offline, hand-made cards)."""

import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.scraping.scrapers.gap import CARD, VIEW_MORE, VIEW_MORE_TEXT
from get_store_url_and_tags.tagging import TagExtractor, TagNormalizer
from get_store_url_and_tags.tagging.size_ranges import page_size_ranges

STORES = Path(__file__).parent.parent / "config" / "stores.json"
NAMES = ("Gap", "OldNavy", "BananaRepublic")
HOSTS = {
    "Gap": "www.gap.com",
    "OldNavy": "oldnavy.gap.com",
    "BananaRepublic": "bananarepublic.gap.com",
}
JEANS = "https://www.gap.com/browse/women/jeans?cid=5664"


def _price(current: str, original: str | None = None) -> str:
    if original is None:
        return f"<span>{current}</span>"
    return (
        f'<span aria-label="Original price: {original}">{original}</span>'
        f'<span aria-label="Current price: {current}">{current}</span>'
    )


def _card(pid: str, name: str, price: str | None) -> str:
    """One card. A card that has not been on the screen (price None) holds no product."""
    if price is None:
        return f'<div data-testid="plp_product-card" id="product{pid}"></div>'
    href = f"https://www.gap.com/browse/product.do?pid={pid}&amp;vid=1&amp;pcid=5664"
    return f"""
    <div data-testid="plp_product-card" id="product{pid}">
      <a href="{href}">
        <img src="https://content.gapinc.com/{pid}_front.png?width=585">
        <img src="https://content.gapinc.com/{pid}_back.png?width=585">
      </a>
      <a href="{href}">
        <h3 data-testid="plp_product-name">{name}</h3>
        <div data-testid="plp_product-price">{price}</div>
      </a>
    </div>"""


def _soup(*cards: str) -> BeautifulSoup:
    return BeautifulSoup("".join(cards), "html.parser")


def test_each_store_has_its_own_name_and_links() -> None:
    soup = _soup(_card("101001002", "Wide Jean", _price("$89.95")))
    for store in NAMES:
        [product] = get_scraper_for_store(store).parse_html(soup, ["Womens"])
        assert product.store == store
        assert product.item_link == f"https://{HOSTS[store]}/browse/product.do?pid=101001002"


def test_a_marked_down_card_has_both_prices_and_a_plain_card_has_no_original() -> None:
    soup = _soup(
        _card("101001002", "Marked Down", _price("$62.00", "$89.95")),
        _card("202002012", "Full Price", _price("$79.50")),
        _card("303003022", "A Range", _price("$24.97 - $31.00", "$39.95 - $44.00")),
    )

    down, plain, ranged = get_scraper_for_store("Gap").parse_html(soup, [])

    assert (down.price_amount, down.original_price_amount) == (Decimal("62.0"), Decimal("89.95"))
    assert (plain.price_amount, plain.original_price_amount) == (Decimal("79.5"), None)
    assert (ranged.price_amount, ranged.original_price_amount) == (
        Decimal("24.97"),
        Decimal("39.95"),
    )
    assert down.item_image_links == [
        "https://content.gapinc.com/101001002_front.png?width=585",
        "https://content.gapinc.com/101001002_back.png?width=585",
    ]


def test_colours_of_one_style_share_a_style_group() -> None:
    soup = _soup(
        _card("101001002", "Wide Jean", _price("$89.95")),
        _card("101001012", "Wide Jean", _price("$89.95")),
        _card("404004002", "Wide Jean", _price("$49.95")),
    )
    scraper = get_scraper_for_store("Gap")

    groups = [scraper.style_group_id(p) for p in scraper.parse_html(soup, [])]

    assert groups == ["Gap:101001", "Gap:101001", "Gap:404004"]


class _Button:
    """The button under the grid; it matches only when its text does."""

    def __init__(self, page: "_Page"):
        self.page, self.text = page, None
        self.first = self

    def filter(self, has_text):
        self.text = has_text
        return self

    async def count(self) -> int:
        return int(bool(self.text.search(self.page.label())))

    async def scroll_into_view_if_needed(self, **kwargs) -> None:
        return None

    async def click(self, **kwargs) -> None:
        if self.page.covered:
            raise PlaywrightTimeoutError("another element intercepts pointer events")
        self.page.shown += 1


class _Page:
    """A category page: "View N more" adds a batch, and a card is empty until scrolled to."""

    def __init__(self, *batches: list[tuple[str, str]], covered=False, never_fill=()):
        self.batches, self.covered, self.never_fill = batches, covered, set(never_fill)
        self.shown, self.filled = 1, set()
        self.mouse = SimpleNamespace(wheel=self._nothing)

    def cards(self) -> list[tuple[str, str]]:
        return [card for batch in self.batches[: self.shown] for card in batch]

    def label(self) -> str:
        if self.shown < len(self.batches):
            return f"View {len(self.batches[self.shown])} more"
        return "Back to top"

    async def _nothing(self, *args, **kwargs) -> None:
        return None

    async def goto(self, url, **kwargs):
        return SimpleNamespace(status=200)

    async def wait_for_selector(self, selector, **kwargs) -> None:
        return None

    async def evaluate(self, script, skip):
        for pid, _name in self.cards():
            card_id = f"product{pid}"
            if card_id not in self.filled and card_id not in skip:
                if pid not in self.never_fill:
                    self.filled.add(card_id)
                return card_id
        return None

    async def wait_for_function(self, script, arg, **kwargs) -> None:
        if isinstance(arg, str):  # waiting for one card to fill
            if arg not in self.filled:
                raise PlaywrightTimeoutError("card stayed empty")
        elif len(self.cards()) <= arg[1]:
            raise PlaywrightTimeoutError("no new card")

    async def content(self) -> str:
        return "".join(
            _card(pid, name, _price("$50.00") if f"product{pid}" in self.filled else None)
            for pid, name in self.cards()
        )

    def locator(self, selector: str):
        if selector == CARD:

            async def count() -> int:
                return len(self.cards())

            return SimpleNamespace(count=count)
        assert selector == VIEW_MORE
        return _Button(self)


FIRST = [("101001002", "One"), ("202002002", "Two")]
SECOND = [("303003002", "Three"), ("101001002", "One")]
THIRD = [("404004002", "Four")]


async def _scrape(page: _Page, max_pages: int = 5):
    return await get_scraper_for_store("Gap").scrape(
        page,
        JEANS,
        ["Womens", "Jeans"],
        page_wait_seconds=0,
        scroll_delay_seconds=0,
        max_pages=max_pages,
    )


async def test_paging_fills_and_reads_every_card_once_and_stops_at_the_end() -> None:
    page = _Page(FIRST, SECOND, THIRD)

    products = await _scrape(page)

    assert [p.item_name for p in products] == ["One", "Two", "Three", "Four"]
    assert page.shown == 3
    assert await get_scraper_for_store("Gap").load_more(page, 0) is False


async def test_paging_stops_at_max_pages() -> None:
    products = await _scrape(_Page(FIRST, SECOND, THIRD), max_pages=2)

    assert [p.item_name for p in products] == ["One", "Two", "Three"]


async def test_a_button_that_cannot_be_clicked_keeps_the_products_read() -> None:
    products = await _scrape(_Page(FIRST, SECOND, covered=True))

    assert [p.item_name for p in products] == ["One", "Two"]


async def test_a_card_that_never_fills_is_passed_over() -> None:
    products = await _scrape(_Page(FIRST + THIRD, never_fill=["202002002"]))

    assert [p.item_name for p in products] == ["One", "Four"]


def test_the_button_text_that_ends_the_list_is_not_view_more() -> None:
    assert VIEW_MORE_TEXT.search("View 1,200 more")
    assert not VIEW_MORE_TEXT.search("Back to top")


def _store(name: str) -> dict:
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    return next(s for s in stores if s["name"] == name)


@pytest.mark.parametrize("name", NAMES)
def test_listed_pages_are_the_stores_own_clothing_pages(name: str) -> None:
    store = _store(name)
    extractor, normalizer = TagExtractor(), TagNormalizer()
    types = set(extractor.rules["category"])
    listed = store["category_allow_list"]
    left_out = ("sale", "gift", "trend", "accessor", "deal", "clearance", "new-arrivals")

    assert len(set(listed)) == len(listed)
    assert store["domain"] == HOSTS[name]
    assert [u for u in listed if not u.startswith(f"https://{HOSTS[name]}/browse/")] == []
    assert [u for u in listed if any(word in u for word in left_out)] == []
    # An umbrella size range page names no type: its products get them from their names.
    assert [
        u
        for u in listed
        if not types & set(normalizer.normalize(extractor.extract(url=u)))
        and not page_size_ranges(name, u)
    ] == []
