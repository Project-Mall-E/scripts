"""Steve Madden parser and paging tests (offline: a saved grid, hand-made cards, robots.txt)."""

import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from bs4 import BeautifulSoup
from protego import Protego

from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.tagging import TagExtractor, TagNormalizer

STORES = Path(__file__).parent.parent / "config" / "stores.json"
FIXTURES = Path(__file__).parent / "fixtures" / "stevemadden"
SITE = "https://www.stevemadden.com/collections/"
HEELS = f"{SITE}womens-heels"


def _card(handle: str, price: str, compare: str = "", marked_down: bool = False) -> str:
    state = "price-is-compare" if marked_down else "price-regular"
    old = (
        f'<span class="sr-only">Comp. value: ${compare}</span>'
        f'<div class="fs-compare"><span>$</span> {compare}</div>'
        if compare
        else ""
    )
    return f"""
    <div class="fs-results-product-card">
      <div class="fs-promo-text"><span class="promo-price">$1.11</span> with code: SHINE</div>
      <a class="fs-product-image-link" href="/collections/womens-heels/products/{handle}">
        <div class="fs-product-main-image-wrapper">
          <img src="https://cdn.test/{handle}.jpg?width=417&amp;v=1"></div></a>
      <span class="fs-product-title">{handle.replace("-", " ").upper()}</span>
      <div class="price-container {state}">
        <span class="sr-only">Current price: ${price}</span>
        <div class="fs-price"><span>$</span> {price}</div>
      </div>
      <div class="compare-container">{old}</div>
    </div>"""


def _grid(*cards: str, results: str) -> str:
    return f'<div class="fs-num-results">{results}</div>{"".join(cards)}'


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def _parse(html: str):
    return get_scraper_for_store("SteveMadden").parse_html(_soup(html), ["Womens", "Shoes"])


def test_only_a_marked_down_card_has_an_original_price_and_the_code_price_is_not_read() -> None:
    down, plain, hidden = _parse(
        _grid(
            _card("aa", "89.99", "119.95", marked_down=True),
            _card("bb", "159.95"),
            _card("cc", "150", "139"),
            results="(3)",
        )
    )

    assert (down.price_amount, down.original_price_amount) == (Decimal("89.99"), Decimal("119.95"))
    assert down.price == "$119.95 $89.99"
    assert (plain.price, plain.original_price_amount) == ("$159.95", None)
    assert (hidden.price, hidden.original_price_amount) == ("$150", None)


def test_a_card_gives_its_name_its_product_link_and_a_larger_photo() -> None:
    html = _card("jaffa-black-leather", "89.99").replace("JAFFA BLACK", "KIDS' JAFFA BLACK/TAN")
    [product] = _parse(_grid(html, results="(1)"))

    assert product.item_name == "Kids' Jaffa Black/Tan Leather"
    assert product.item_link == "https://www.stevemadden.com/products/jaffa-black-leather"
    assert product.item_image_links == ["https://cdn.test/jaffa-black-leather.jpg?width=1080&v=1"]


def test_the_saved_grid_gives_its_products_and_not_the_promotion_tile() -> None:
    soup = _soup((FIXTURES / "womens-booties.html").read_text(encoding="utf-8"))
    scraper = get_scraper_for_store("SteveMadden")
    products = scraper.parse_html(soup, ["Womens", "Shoes"])

    assert soup.select_one(".fs-promo-tile-product-wrapper") is not None
    assert len({p.item_link for p in products}) == len(products) == 6
    assert all(p.item_name and p.price_amount and p.item_image_links for p in products)
    assert sum(p.original_price_amount is not None for p in products) == 3
    assert scraper.next_page_url(soup, f"{SITE}womens-booties") == f"{SITE}womens-booties?page=2"


def test_the_count_is_read_in_both_of_the_forms_the_site_uses() -> None:
    scraper = get_scraper_for_store("SteveMadden")
    card = _card("aa", "10")

    for count in ("(1)", "1 results", "", "(0)"):
        assert scraper.next_page_url(_soup(_grid(card, results=count)), HEELS) is None, count
    for count in ("(450)", "1,173 results"):
        more = _soup(_grid(card, results=count))
        assert scraper.next_page_url(more, f"{HEELS}?page=2") == f"{HEELS}?page=3", count


class _Page:
    """A page whose grid reaches the HTML only after the shadow root is copied into it."""

    def __init__(self, pages: dict[str, str]):
        self.pages, self.visited, self.copied = pages, [], False
        self.mouse = SimpleNamespace(wheel=self._nothing)

    async def _nothing(self, *args, **kwargs) -> None:
        return None

    async def goto(self, url, **kwargs):
        self.visited.append(url)
        self.copied = False
        return SimpleNamespace(status=200)

    async def wait_for_selector(self, selector, **kwargs) -> None:
        return None

    async def evaluate(self, script: str) -> None:
        assert "#fast-simon-serp-app" in script and "shadowRoot" in script
        self.copied = True

    async def content(self) -> str:
        return self.pages[self.visited[-1]] if self.copied else "<html></html>"


async def _scrape(page: _Page, max_pages: int):
    return await get_scraper_for_store("SteveMadden").scrape(
        page, HEELS, ["Womens"], page_wait_seconds=0, scroll_delay_seconds=0, max_pages=max_pages
    )


async def test_paging_reads_the_growing_page_adds_the_shoes_tag_and_stops_at_the_count() -> None:
    first, second = _card("aa", "10"), _card("bb", "20")
    page = _Page(
        {
            HEELS: _grid(first, results="(2)"),
            f"{HEELS}?page=2": _grid(first, second, results="(2)"),
        }
    )

    products = await _scrape(page, max_pages=5)

    assert [p.item_link.rsplit("/", 1)[1] for p in products] == ["aa", "bb"]
    assert all(p.tags == ["Womens", "Shoes"] for p in products)
    assert page.visited == [HEELS, f"{HEELS}?page=2"]


async def test_paging_stops_at_max_pages() -> None:
    cards = [_card(f"p{n}", "10") for n in range(3)]
    page = _Page(
        {
            HEELS: _grid(cards[0], results="(9)"),
            f"{HEELS}?page=2": _grid(*cards[:2], results="(9)"),
            f"{HEELS}?page=3": _grid(*cards, results="(9)"),
        }
    )

    assert len(await _scrape(page, max_pages=2)) == 2
    assert page.visited == [HEELS, f"{HEELS}?page=2"]


def _store() -> dict:
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    return next(s for s in stores if s["name"] == "SteveMadden")


def test_robots_txt_allows_every_listed_page_its_next_pages_and_the_size_feed() -> None:
    rules = Protego.parse((FIXTURES / "robots.txt").read_text(encoding="utf-8"))
    queries = ("", "?page=2", "?page=5")
    asked = [u + q for u in _store()["category_allow_list"] for q in queries]
    asked.append("https://www.stevemadden.com/products.json?limit=250&page=2")

    assert [u for u in asked if not rules.can_fetch(u, "ClothingAggregatorBot")] == []
    assert not rules.can_fetch(f"{HEELS}?sort_by=price", "ClothingAggregatorBot")


def test_listed_pages_are_shoe_pages_for_one_group_within_the_page_budget() -> None:
    urls = _store()["category_allow_list"]
    extractor, normalizer = TagExtractor(), TagNormalizer()

    assert len(set(urls)) == len(urls) == 19
    assert len(urls) * _store()["max_pages"] <= 500
    for url in urls:
        slug = url.removeprefix(SITE)
        group = slug.split("-", 1)[0]
        tags = set(normalizer.normalize(extractor.extract(url=url)))
        assert {"womens": "Womens", "mens": "Mens", "kids": "Kids"}[group] in tags, url
        assert not {"Sale", "Accessories"} & tags, url
        assert not any(w in slug for w in ("sale", "gift", "clearance", "arrivals", "best")), url
