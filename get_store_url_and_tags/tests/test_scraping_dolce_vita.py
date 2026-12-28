"""Dolce Vita parser and paging tests (offline: a saved page, hand-made cards, robots.txt)."""

import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from bs4 import BeautifulSoup
from protego import Protego

from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.tagging import TagExtractor, TagNormalizer

STORES = Path(__file__).parent.parent / "config" / "stores.json"
FIXTURES = Path(__file__).parent / "fixtures" / "dolcevita"
SITE = "https://www.dolcevita.com/collections/"
BOOTS = f"{SITE}shoes-boots-booties"


def _card(handle: str, price: str, compare: str = "", marked_down: bool = False) -> str:
    state = "price-is-compare" if marked_down else "price-regular"
    old = (
        '<div class="fs-compare"><span class="sr-only">Original price discounted:</span>'
        f"<span>$</span> {compare}</div>"
        if compare
        else ""
    )
    return f"""
    <div class="fs-results-product-card">
      <a class="fs-product-image-link" href="/collections/shoes-boots-booties/products/{handle}">
        <div class="fs-product-main-image-wrapper">
          <img src="https://cdn.test/{handle}.jpg?width=417&amp;v=1"></div></a>
      <div class="fs_promo_cstm">$1.11 with code EXTRA</div>
      <span class="fs-product-title">{handle.replace("-", " ")} H2O boots</span>
      <div class="price-container {state}">
        <div class="fs-price"><span class="sr-only">Current price:</span><span>$</span> {price}</div>
      </div>
      <div class="compare-container">{old}</div>
    </div>"""


def _grid(*cards: str, results: int) -> str:
    return f'<div class="fs-num-results">{results} Results</div>{"".join(cards)}'


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def _parse(html: str):
    return get_scraper_for_store("DolceVita").parse_html(_soup(html), ["Womens", "Shoes"])


def test_only_a_marked_down_card_has_an_original_price_and_the_code_price_is_not_read() -> None:
    down, plain, hidden = _parse(
        _grid(
            _card("aa", "89.90", "139", marked_down=True),
            _card("bb", "260"),
            # A card that is not marked down still holds a hidden, lower "compare" price.
            _card("cc", "150", "139"),
            results=3,
        )
    )

    assert (down.price_amount, down.original_price_amount) == (Decimal("89.90"), Decimal("139"))
    assert down.price == "$139 $89.90"
    assert (plain.price, plain.original_price_amount) == ("$260", None)
    assert (hidden.price, hidden.original_price_amount) == ("$150", None)


def test_a_card_gives_its_name_its_product_link_and_a_larger_photo() -> None:
    [product] = _parse(_grid(_card("genno-black", "129.90"), results=1))

    assert product.item_name == "Genno Black H2O Boots"
    assert product.item_link == "https://www.dolcevita.com/products/genno-black"
    assert product.item_image_links == ["https://cdn.test/genno-black.jpg?width=1080&v=1"]


def test_the_saved_page_gives_its_products_and_not_the_promotion_tile() -> None:
    soup = _soup((FIXTURES / "shoes-sneakers.html").read_text(encoding="utf-8"))
    scraper = get_scraper_for_store("DolceVita")
    products = scraper.parse_html(soup, ["Womens", "Shoes"])

    assert soup.select_one(".fs-promo-tile-product-wrapper") is not None
    assert len({p.item_link for p in products}) == len(products) == 6
    assert all(p.item_name and p.price_amount and p.item_image_links for p in products)
    assert sum(p.original_price_amount is not None for p in products) == 3
    assert scraper.next_page_url(soup, f"{SITE}shoes-sneakers") == f"{SITE}shoes-sneakers?page=2"


def test_no_next_page_once_the_count_is_shown_or_when_there_is_no_count() -> None:
    scraper = get_scraper_for_store("DolceVita")
    card = _card("aa", "10")

    assert scraper.next_page_url(_soup(_grid(card, results=1)), BOOTS) is None
    assert scraper.next_page_url(_soup(card), BOOTS) is None
    assert scraper.next_page_url(_soup(_grid(results=152)), BOOTS) is None
    more = _soup(_grid(card, results=1152))
    assert scraper.next_page_url(more, f"{BOOTS}?page=2") == f"{BOOTS}?page=3"


class _Page:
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


async def test_paging_reads_the_growing_page_adds_the_store_tags_and_stops_at_the_count() -> None:
    first, second = _card("aa", "10"), _card("bb", "20")
    page = _Page(
        {BOOTS: _grid(first, results=2), f"{BOOTS}?page=2": _grid(first, second, results=2)}
    )

    products = await get_scraper_for_store("DolceVita").scrape(
        page, BOOTS, ["Boots"], page_wait_seconds=0, scroll_delay_seconds=0, max_pages=5
    )

    assert [p.item_link.rsplit("/", 1)[1] for p in products] == ["aa", "bb"]
    assert all(p.tags == ["Boots", "Womens", "Shoes"] for p in products)
    assert page.visited == [BOOTS, f"{BOOTS}?page=2"]


def _store() -> dict:
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    return next(s for s in stores if s["name"] == "DolceVita")


def test_robots_txt_allows_every_listed_page_and_its_next_pages() -> None:
    rules = Protego.parse((FIXTURES / "robots.txt").read_text(encoding="utf-8"))
    queries = ("", "?page=2", "?page=5")
    asked = [u + q for u in _store()["category_allow_list"] for q in queries]

    assert [u for u in asked if not rules.can_fetch(u, "ClothingAggregatorBot")] == []
    assert not rules.can_fetch(f"{BOOTS}?sort_by=price", "ClothingAggregatorBot")


def test_listed_pages_are_shoe_category_pages_within_the_page_budget() -> None:
    urls = _store()["category_allow_list"]
    extractor, normalizer = TagExtractor(), TagNormalizer()

    assert len(set(urls)) == len(urls) == 7
    assert len(urls) * _store()["max_pages"] <= 500
    for url in urls:
        assert url.startswith(f"{SITE}shoes-"), url
        tags = set(normalizer.normalize(extractor.extract(url=url)))
        print(url.removeprefix(SITE), sorted(tags))
        assert not {"Mens", "Kids", "Sale", "Accessories"} & tags, url
