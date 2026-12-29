"""Kendra Scott parser: prices, links, tags, "View More" paging and robots.txt."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from bs4 import BeautifulSoup
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from protego import Protego

from get_store_url_and_tags.config import load_config
from get_store_url_and_tags.scraping.orchestrator import merge_duplicate_products
from get_store_url_and_tags.scraping.scrapers.kendra_scott import (
    GRID_CARD,
    KendraScottScraper,
)
from get_store_url_and_tags.tagging.gender import apply_gender

FIXTURES = Path(__file__).parent / "fixtures" / "kendrascott"
ROBOTS = Path(__file__).parent / "data" / "robots" / "KendraScott.txt"
BASE = "https://www.kendrascott.com"


def _parsed(name: str):
    soup = BeautifulSoup((FIXTURES / name).read_text(), "html.parser")
    return {p.item_name: p for p in KendraScottScraper().parse_html(soup, ["Womens"])}


def test_marked_down_card_keeps_both_prices_and_is_tagged_sale():
    product = _parsed("jewelry-rings.html")["Tiger Striped Daphne Gold Cocktail Ring"]

    assert (product.price_amount, product.original_price_amount) == (
        Decimal("64.97"),
        Decimal("85.00"),
    )
    assert product.tags == ["Womens", "Sale"]


def test_card_with_one_price_has_no_original_price():
    product = _parsed("jewelry-rings.html")["Jamie Gold Band Ring"]

    assert (product.price_amount, product.original_price_amount) == (75, None)
    assert product.tags == ["Womens"]


def test_every_card_has_product_photos_only():
    products = _parsed("jewelry-necklaces.html")

    assert len(products) == 24
    for product in products.values():
        assert product.item_image_links
        assert all("/Catalogs/" in url for url in product.item_image_links)


def test_no_break_space_in_a_link_is_encoded():
    product = _parsed("jewelry-necklaces.html")["Tatum April Short Pendant Necklace"]

    assert product.item_link == (
        f"{BASE}/jewelry/necklaces/tatum-april-short-pendant-necklace%C2%A0/196088949680.html"
    )


def test_a_piece_on_a_mens_page_and_a_general_page_is_mens_only():
    on_general = _parsed("jewelry-rings.html")["Jamie Gold Band Ring"]
    on_general.tags, on_general.categories = ["Accessories"], [{"tags": ["Accessories"]}]
    on_mens = replace(on_general, tags=["Mens", "Accessories"], categories=[{"tags": ["Mens"]}])
    other = _parsed("jewelry-rings.html")["Tatum June Band Ring"]
    other.tags, other.categories = ["Accessories"], [{"tags": ["Accessories"]}]
    store = next(s for s in load_config().stores if s.name == "KendraScott")

    merged, _ = merge_duplicate_products([on_general, on_mens, other])
    for product in merged:
        apply_gender(product, store.default_gender)

    assert [p.tags for p in merged] == [["Accessories", "Mens"], ["Accessories", "Womens"]]


class _Grid:
    """A page whose "View More" button adds 24 cards until the list ends."""

    def __init__(self, total: int):
        self.total = total
        self.shown = min(24, total)
        self.clicks = 0

    def locator(self, selector):
        grid = self

        class _Locator:
            first = None

            async def count(self):
                if selector == GRID_CARD:
                    return grid.shown
                return int(grid.shown < grid.total)

            async def dispatch_event(self, event):
                grid.clicks += 1
                grid.shown = min(grid.shown + 24, grid.total)

        locator = _Locator()
        locator.first = locator
        return locator

    async def wait_for_function(self, script, arg, **options):
        if self.shown <= arg[1]:
            raise PlaywrightTimeoutError("no new cards")


async def test_view_more_loads_the_next_cards_and_stops_at_the_end():
    grid = _Grid(total=50)
    scraper = KendraScottScraper()

    assert [await scraper.load_more(grid) for _ in range(3)] == [True, True, False]
    assert (grid.shown, grid.clicks) == (50, 2)


async def test_a_card_without_a_price_does_not_end_the_list():
    grid = _Grid(total=50)

    async def never_all_priced(script, arg, **options):
        raise PlaywrightTimeoutError("one card has no price")

    grid.wait_for_function = never_all_priced

    assert await KendraScottScraper().load_more(grid) is True
    assert grid.shown == 48


def test_robots_allows_the_listed_pages_and_the_paging_address():
    robots = Protego.parse(ROBOTS.read_text())
    store = next(s for s in load_config().stores if s.name == "KendraScott")
    paging = (
        f"{BASE}/api/bloomreach-caching/?start=24&rows=24&q=necklaces&sort=&request_type=search"
    )

    assert len(store.category_allow_list) == 8
    for url in [*store.category_allow_list, paging]:
        assert robots.can_fetch(url, "ClothingAggregatorBot"), url
