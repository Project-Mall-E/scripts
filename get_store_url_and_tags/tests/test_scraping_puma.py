"""Puma parser and paging tests (offline: hand-made cards and the saved robots.txt)."""

import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from bs4 import BeautifulSoup
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from protego import Protego

from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.tagging import TagExtractor, TagNormalizer

STORES = Path(__file__).parent.parent / "config" / "stores.json"
ROBOTS = Path(__file__).parent / "fixtures" / "puma" / "robots.txt"
BASKETBALL = "https://us.puma.com/us/en/men/shoes/basketball"


def _card(style: str, name: str, price: str, sale: str = "", swatch: str = "01", link=True) -> str:
    href = f' href="/us/en/pd/{name.lower()}/{style}?swatch={swatch}"' if link else ""
    current = f'<span data-test-id="sale-price">{sale}</span>' if sale else ""
    struck = ' class="line-through"' if sale else ""
    return f"""
    <li data-test-id="product-list-item">
      <a data-test-id="product-list-item-link"{href}></a>
      <img src="https://images.puma.com/image/upload/f_auto,w_300,h_300/{style}/{swatch}/a">
      <h2>{name}</h2><span class="sr-only">Puma Black</span><h3>Men's Sneakers</h3>
      {current}<span data-test-id="price"{struck}>{price}</span>
    </li>"""


def _parse(*cards: str):
    soup = BeautifulSoup("".join(cards), "html.parser")
    return get_scraper_for_store("Puma").parse_html(soup, ["Mens"])


def test_a_marked_down_card_has_both_prices_and_a_plain_card_has_no_original() -> None:
    down, plain = _parse(
        _card("100001", "Mayze", "$95.00", sale="$42.99"), _card("200002", "Suede", "$80.00")
    )

    assert (down.price_amount, down.original_price_amount) == (
        Decimal("42.99"),
        Decimal("95.00"),
    )
    assert (plain.price_amount, plain.original_price_amount) == (Decimal("80.00"), None)


def test_name_link_and_image_of_a_card() -> None:
    [product] = _parse(_card("100001", "Mayze", "$95.00", swatch="08"))

    assert product.item_name == "Mayze Men's Sneakers"
    assert product.item_link == "https://us.puma.com/us/en/pd/mayze/100001"
    assert product.item_image_links == [
        "https://images.puma.com/image/upload/f_auto,w_600,h_600/100001/08/a"
    ]


class _Page:
    """A category page: each scroll to the last card adds a batch of cards."""

    def __init__(self, *batches: list[str], no_link: tuple[str, ...] = ()):
        self.batches, self.shown = batches, 1
        self.no_link = set(no_link)  # styles whose link appears only after a scroll to the card
        self.mouse = SimpleNamespace(wheel=self._nothing)

    def styles(self) -> list[str]:
        return [style for batch in self.batches[: self.shown] for style in batch]

    async def _nothing(self, *args, **kwargs) -> None:
        return None

    async def goto(self, url, **kwargs):
        return SimpleNamespace(status=200)

    async def wait_for_selector(self, selector, **kwargs) -> None:
        return None

    async def evaluate(self, script, skip=None):
        if skip is None:  # the scroll to the last card
            self.shown = min(self.shown + 1, len(self.batches))
            return None
        for i, style in enumerate(self.styles()):
            if style in self.no_link and i not in skip:
                self.no_link.discard(style)
                return i
        return None

    async def wait_for_function(self, script, arg, **kwargs) -> None:
        if isinstance(arg, list) and len(self.styles()) <= arg[1]:
            raise PlaywrightTimeoutError("no new card")

    async def content(self) -> str:
        return "".join(
            _card(style, f"Shoe{style}", "$50.00", link=style not in self.no_link)
            for style in self.styles()
        )

    def locator(self, selector: str):
        async def count() -> int:
            return len(self.styles())

        return SimpleNamespace(count=count)


async def _scrape(page: _Page, max_pages: int = 5):
    products = await get_scraper_for_store("Puma").scrape(
        page,
        BASKETBALL,
        ["Mens", "Shoes"],
        page_wait_seconds=0,
        scroll_delay_seconds=0,
        max_pages=max_pages,
    )
    return [p.item_link.rsplit("/", 1)[1] for p in products]


async def test_paging_reads_the_next_cards_once_each_and_stops_at_the_end() -> None:
    page = _Page(["1", "2"], ["3", "1"], ["4"])

    assert await _scrape(page) == ["1", "2", "3", "4"]
    assert await get_scraper_for_store("Puma").load_more(page, 0) is False


async def test_paging_stops_at_max_pages() -> None:
    assert await _scrape(_Page(["1"], ["2"], ["3"]), max_pages=2) == ["1", "2"]


async def test_a_card_with_no_link_is_scrolled_to_before_it_is_read() -> None:
    assert await _scrape(_Page(["1", "2"], no_link=("2",))) == ["1", "2"]


def _store() -> dict:
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    return next(s for s in stores if s["name"] == "Puma")


def test_robots_txt_allows_every_listed_page_and_the_paging_request() -> None:
    rules = Protego.parse(ROBOTS.read_text(encoding="utf-8"))
    pages = [*_store()["seed_urls"], "https://us.puma.com/api/graphql"]

    assert [u for u in pages if not rules.can_fetch(u, "ClothingAggregatorBot")] == []


def test_listed_pages_are_shoe_pages_with_the_right_tags() -> None:
    urls = _store()["seed_urls"]
    extractor, normalizer = TagExtractor(), TagNormalizer()
    genders = {"women": "Womens", "men": "Mens", "kids": "Kids"}

    assert len(set(urls)) == len(urls) == 24
    assert len(urls) * _store()["max_pages"] <= 500
    for url in urls:
        assert "?" not in url
        segments = url.removeprefix("https://us.puma.com/us/en/").split("/")
        assert segments[1] == "shoes"
        tags = set(normalizer.normalize(extractor.extract(url=url)))
        assert "Shoes" in tags, url
        assert tags & set(genders.values()) == {genders[segments[0]]}, url
