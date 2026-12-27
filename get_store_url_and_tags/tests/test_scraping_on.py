"""On parser and paging tests (offline: a saved page, hand-made cards and the saved robots.txt)."""

import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from bs4 import BeautifulSoup
from protego import Protego

from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.tagging import TagExtractor, TagNormalizer

STORES = Path(__file__).parent.parent / "config" / "stores.json"
FIXTURES = Path(__file__).parent / "fixtures" / "on"
WOMENS = "https://www.on.com/en-us/shop/womens/shoes"


def _card(sku: str, price: str, original: str = "") -> str:
    before = f'<span class="_basePrice_9zz_2">{original}</span>' if original else ""
    return f"""
    <article data-test-id="productCard-{sku}">
      <a data-wk-name="productCardLink" href="/en-us/products/shoe/womens/{sku}"></a>
      <a data-test-id="productSiblingButton-1" href="/en-us/products/shoe/womens/other-{sku}"></a>
      <p data-test-id="productTitle">Cloud {sku}</p>
      <p data-test-id="productSummary">Women – Training</p>
      <p data-test-id="productPrice"><span class="_price_9zz_1">{price}</span>{before}</p>
    </article>"""


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def _parse(*cards: str):
    return get_scraper_for_store("On").parse_html(_soup("".join(cards)), ["Womens", "Shoes"])


def test_a_marked_down_card_has_both_prices_and_a_plain_card_has_no_original() -> None:
    down, plain = _parse(_card("a1", "$110.00", "$160.00"), _card("b2", "$150.00"))

    assert (down.price_amount, down.original_price_amount) == (Decimal("110"), Decimal("160"))
    assert (plain.price_amount, plain.original_price_amount) == (Decimal("150"), None)


def test_only_the_main_link_of_a_card_is_read() -> None:
    [product] = _parse(_card("a1", "$110.00"))

    assert product.item_name == "Cloud a1, Women – Training"
    assert product.item_link == "https://www.on.com/en-us/products/shoe/womens/a1"


def test_the_swatches_of_other_colours_are_not_taken_as_photos() -> None:
    card = """
    <article data-test-id="productCard-0">
      <a data-wk-name="productCardLink" href="/a"><img src="https://img.test/mine.png"></a>
      <a data-test-id="productSiblingButton-1" href="/b"><img src="https://img.test/other.png"></a>
    </article>"""
    scraper = get_scraper_for_store("On")

    assert scraper.extract_images(_soup(card).article) == ["https://img.test/mine.png"]


def test_the_saved_page_gives_its_products_and_its_next_page() -> None:
    soup = _soup((FIXTURES / "shoes-womens.html").read_text(encoding="utf-8"))
    scraper = get_scraper_for_store("On")
    products = scraper.parse_html(soup, ["Womens", "Shoes"])

    assert len({p.item_link for p in products}) == len(products) == 9
    assert all(p.price_amount and p.item_image_links for p in products)
    assert all("w=1000&h=1000" in u for p in products for u in p.item_image_links)
    assert scraper.next_page_url(soup, WOMENS) == f"{WOMENS}?page=2"


def test_a_show_more_link_to_another_place_is_not_followed() -> None:
    scraper = get_scraper_for_store("On")
    for href in (
        "/en-us/shop/mens/shoes?page=2",
        "/en-us/shop/womens/shoes?page=2&sort=price",
        "https://example.com/en-us/shop/womens/shoes?page=2",
    ):
        link = _soup(f'<a aria-label="Show more products" href="{href}">Show more</a>')

        assert scraper.next_page_url(link, WOMENS) is None, href


class _Page:
    """A category whose second address holds the whole list, as on the site."""

    def __init__(self, pages: dict[str, str]):
        self.pages, self.visited = pages, []
        self.mouse = SimpleNamespace(wheel=self._nothing)

    async def _nothing(self, *args, **kwargs) -> None:
        return None

    async def goto(self, url, **kwargs):
        self.visited.append(url)
        return SimpleNamespace(status=200)

    async def wait_for_selector(self, selector, **kwargs) -> None:
        return None

    async def content(self) -> str:
        return self.pages[self.visited[-1]]


async def test_paging_reads_the_next_products_once_each_and_stops_at_the_end() -> None:
    more = '<a aria-label="Show more products" href="?page=2">Show more</a>'
    first, second = _card("a1", "$110.00"), _card("b2", "$150.00")
    page = _Page({WOMENS: first + more, f"{WOMENS}?page=2": first + second})

    products = await get_scraper_for_store("On").scrape(
        page,
        WOMENS,
        ["Womens", "Shoes"],
        page_wait_seconds=0,
        scroll_delay_seconds=0,
        max_pages=5,
    )

    assert [p.item_link.rsplit("/", 1)[1] for p in products] == ["a1", "b2"]
    assert page.visited == [WOMENS, f"{WOMENS}?page=2"]


def _store() -> dict:
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    return next(s for s in stores if s["name"] == "On")


def test_robots_txt_allows_every_listed_page_and_its_next_pages() -> None:
    rules = Protego.parse((FIXTURES / "robots.txt").read_text(encoding="utf-8"))
    pages = _store()["category_allow_list"]
    asked = [u + query for u in pages for query in ("", "?page=2")]

    assert [u for u in asked if not rules.can_fetch(u, "ClothingAggregatorBot")] == []


def test_listed_pages_are_shoe_pages_with_the_right_tags() -> None:
    urls = _store()["category_allow_list"]
    extractor, normalizer = TagExtractor(), TagNormalizer()
    genders = {"womens": "Womens", "mens": "Mens", "kids": "Kids"}

    assert len(set(urls)) == len(urls) == 27
    assert len(urls) * _store()["max_pages"] <= 500
    for url in urls:
        segments = url.removeprefix("https://www.on.com/en-us/shop/").split("/")
        assert segments[1] == "shoes"
        tags = set(normalizer.normalize(extractor.extract(url=url)))
        assert "Shoes" in tags, url
        assert tags & set(genders.values()) == {genders[segments[0]]}, url
