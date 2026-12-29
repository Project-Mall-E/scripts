"""Johnnie-O parser, paging and tag tests (offline: saved cards, hand-made cards, robots.txt)."""

import json
from decimal import Decimal
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from protego import Protego

from get_store_url_and_tags.discovery.pipeline import tag_urls
from get_store_url_and_tags.models import DiscoveredURL
from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.scraping.scrapers.johnnie_o import read_page_data
from get_store_url_and_tags.tagging import TagExtractor, TagNormalizer

STORES = Path(__file__).parent.parent / "config" / "stores.json"
FIXTURES = Path(__file__).parent / "fixtures" / "johnnieo"
SITE = "https://www.johnnie-o.com/collections/"
PRODUCTS = "https://www.johnnie-o.com/products/"
FILES = "https://cdn.shopify.com/s/files/1/2275/0137/files/"


def _store() -> dict:
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    return next(s for s in stores if s["name"] == "JohnnieO")


def _saved() -> BeautifulSoup:
    html = (FIXTURES / "mens-polos-last-page.html").read_text(encoding="utf-8")
    return BeautifulSoup(html, "html.parser")


def _scraper():
    return get_scraper_for_store("JohnnieO")


def _stream(nodes: list[dict], pages: int = 1) -> str:
    """A category's data as the site sends it: one flat list of values and index references."""
    values: list = []

    def put(value) -> int:
        index = len(values)
        values.append(None)
        if isinstance(value, dict):
            values[index] = {f"_{put(k)}": put(v) for k, v in value.items()}
        elif isinstance(value, list):
            values[index] = [put(v) for v in value]
        else:
            values[index] = value
        return index

    data: dict = {"collection": {"nodes": nodes, "filters": [], "pageInfo": {}}}
    if pages > 1:
        data["pagination"] = {"pageCount": pages}
    put(data)
    text = json.dumps(json.dumps(values) + "\n")
    return f"<script>window.__reactRouterContext.streamController.enqueue({text});</script>"


def _card(handle: str, name: str, now: str = "$10", was: str = "", color: str = "Navy") -> str:
    old = f'<span class="product--compare-at-price">{was}</span>' if was else ""
    return f"""
    <div class="product-card--inner">
      <div class="product-card--image-container">
        <h3 class="product-badge">40% Off</h3>
        <picture><img src="{FILES}{handle}.jpg?v=1&amp;width=450"></picture>
      </div>
      <div data-rating>4.7 (556)</div>
      <h3 class="product-card--title">
        <a href="/collections/x/products/{handle}?color={color}"><span>{name}</span></a></h3>
      <div><span>Original price:</span>{old}
        <span>Current price:</span><span class="product-card--price">{now}</span></div>
    </div>"""


def _grid(cards: str) -> str:
    return f'<div class="plp--products--row">{cards}</div>'


def _parse(cards: str, page_tags: list[str] | None = None, nodes: list[dict] | None = None):
    soup = BeautifulSoup(_grid(cards) + _stream(nodes or []), "html.parser")
    return _tagged(soup, page_tags or [])


def _tagged(soup: BeautifulSoup, page_tags: list[str]):
    """What `scrape` gives for one loaded page."""
    scraper = _scraper()
    products = scraper.parse_html(soup, page_tags)
    for product in products:
        scraper.tag_product(product, page_tags)
    return products


def test_the_saved_page_gives_every_card_and_one_link_per_product() -> None:
    products = _tagged(_saved(), ["Mens", "Tops"])

    assert len(products) == 50
    assert len({p.item_link for p in products}) == 33
    first = products[0]
    assert (first.item_name, first.price, first.item_link) == (
        "Merino Blend Long Sleeve Polo",
        "$298",
        f"{PRODUCTS}jmsw100350_26fa_lake_merino-blend-polo",
    )
    assert first.original_price_amount is None
    assert first.tags == ["Mens", "Tops"]
    assert first.item_image_links == [
        f"{FILES}FA26_MENS_OF_JMSW100350_MERINOBLENDPOLO_PORT_024.jpg?v=1788199181&width=1080"
    ]
    assert all(p.item_image_links and p.price_amount for p in products)
    assert not any("?" in p.item_link or "/collections/" in p.item_link for p in products)


def test_a_marked_down_card_gives_both_prices_and_a_one_price_card_gives_none() -> None:
    plain, same, down = _parse(
        _card("a", "A polo", now="$98")
        + _card("b", "B polo", now="$40", was="$40")
        + _card("c", "C polo", now="$1,044", was="$1,270"),
        ["Mens", "Sale"],
    )

    assert (plain.price_amount, plain.original_price_amount) == (Decimal("98"), None)
    assert (same.price_amount, same.original_price_amount) == (Decimal("40"), None)
    assert (down.price_amount, down.original_price_amount) == (Decimal("1044"), Decimal("1270"))
    assert ["Sale" in p.tags for p in (plain, same, down)] == [False, False, True]


def test_the_colors_of_a_style_share_one_link() -> None:
    navy, wake = _parse(_card("a", "A polo", color="Navy") + _card("a", "A polo", color="Wake"))

    assert navy.item_link == wake.item_link == f"{PRODUCTS}a"


@pytest.mark.parametrize(
    ("name", "page_tags", "data_tags", "expected"),
    [
        ("A polo", ["Mens"], ["Gender:Women"], ["Mens", "Tops"]),
        ("A polo", ["Womens"], [], ["Womens", "Tops"]),
        ("A polo", ["Kids"], [], ["Kids", "Tops"]),
        # A page whose address names nobody: the name, then the data, then men.
        ("Women's polo", [], ["Gender:Men"], ["Womens", "Tops"]),
        ("Ashby Jr. puffer jacket", [], [], ["Kids", "Outerwear"]),
        ("A polo", [], ["Gender:Boys"], ["Kids", "Tops"]),
        ("A polo", [], ["Department:Women"], ["Womens", "Tops"]),
        ("A polo", [], ["Gender:Men", "Gender:Women"], ["Mens", "Womens", "Tops"]),
        ("A polo", [], [], ["Mens", "Tops"]),
        # The name's type wins over the page's.
        ("Game day belt", ["Womens", "Tops"], [], ["Womens", "Accessories"]),
        ("Sure shot sneaker", ["Mens"], [], ["Mens", "Shoes"]),
        ("Half elastic swim trunks", ["Mens"], [], ["Mens", "Swimwear"]),
        ("Knit sport coat", ["Mens", "Activewear", "Outerwear"], [], ["Mens", "Outerwear"]),
        ("Camo tote bag", ["Mens"], [], ["Mens", "Accessories", "Bags"]),
        ("Merino yak rib crew", ["Mens"], [], ["Mens", "Sweaters"]),
        ("Mini football", ["Womens", "Accessories"], [], ["Womens", "Accessories"]),
    ],
)
def test_a_product_gets_its_gender_and_type(name, page_tags, data_tags, expected) -> None:
    nodes = [{"handle": "other", "title": name, "tags": data_tags}]

    (product,) = _parse(_card("x", name), page_tags, nodes)

    assert product.tags == expected


def test_a_card_of_the_slider_under_the_grid_is_not_read() -> None:
    slider = f'<div class="slick-slider">{_card("s", "Slider polo")}</div>'
    html = _grid(_card("g", "Grid dress")) + slider + _stream([])

    products = _scraper().parse_html(BeautifulSoup(html, "html.parser"), ["Womens"])

    assert [p.item_name for p in products] == ["Grid dress"]


def test_gift_goods_are_not_products() -> None:
    assert _parse(_card("g", "E-Gift Card") + _card("b", "Gift Box")) == []


def test_the_data_gives_the_card_count_and_the_page_count() -> None:
    data = read_page_data(str(_saved()))

    assert data is not None
    assert (data.cards, data.pages) == (50, 2)
    assert read_page_data("<html></html>") is None


def test_paging_stops_at_the_last_page_without_an_error() -> None:
    scraper = _scraper()
    first = BeautifulSoup(_stream([{"handle": "a"}], pages=3), "html.parser")
    one_page = BeautifulSoup(_stream([{"handle": "a"}]), "html.parser")
    url = f"{SITE}mens-polos"

    assert scraper.next_page_url(first, url) == f"{url}?page=2"
    assert scraper.next_page_url(first, f"{url}?page=3") is None
    assert scraper.next_page_url(_saved(), f"{url}?page=2") is None
    assert scraper.next_page_url(one_page, url) is None
    assert scraper.is_normal_end(BeautifulSoup(_stream([]), "html.parser"))
    assert not scraper.is_normal_end(one_page)


class _Page:
    """A page that draws its cards in the given steps, then stays at the last count."""

    def __init__(self, counts: list[int], wanted: int):
        self.counts, self.waits = counts, 0
        self.html = _stream([{"handle": str(i)} for i in range(wanted)])

    async def content(self) -> str:
        return self.html

    def locator(self, selector):
        return self

    async def count(self) -> int:
        return self.counts[min(self.waits, len(self.counts) - 1)]

    async def wait_for_timeout(self, ms) -> None:
        self.waits += 1


async def test_the_page_is_read_only_after_all_its_cards_stay_drawn() -> None:
    """The site draws a few cards, then all of them, and goes back to a few for a moment."""
    page = _Page([8, 27, 27, 8, 27], wanted=27)

    await _scraper().wait_until_settled(page)

    assert await page.count() == 27
    assert page.waits == 8


def test_the_listed_pages_are_allowed_by_robots_and_are_not_skipped() -> None:
    rules = Protego.parse((FIXTURES / "robots.txt").read_text(encoding="utf-8"))
    pages = _store()["category_allow_list"]

    assert len(pages) == len(set(pages))
    for url in pages:
        assert rules.can_fetch(url, "ClothingAggregatorBot"), url
    found = [DiscoveredURL(url=url, store_name="JohnnieO") for url in pages]
    links = tag_urls(found, TagExtractor(), TagNormalizer())
    assert [link.url for link in links] == pages
    assert rules.can_fetch(f"{SITE}mens-polos?page=2", "ClothingAggregatorBot")
