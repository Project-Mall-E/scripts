"""Dr. Martens parser and paging tests (offline: a saved page, hand-made cards, robots.txt)."""

import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from bs4 import BeautifulSoup
from protego import Protego

from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.tagging import TagExtractor, TagNormalizer

STORES = Path(__file__).parent.parent / "config" / "stores.json"
FIXTURES = Path(__file__).parent / "fixtures" / "drmartens"
SITE = "https://www.drmartens.com/us/en/"
BOOTS = f"{SITE}womens/boots/c/01010000"


def _card(sku: str, price: str, original: str = "") -> str:
    before = f"<s><span>{original}</span></s>" if original else ""
    return f"""
    <div class="Ab1_inner">
      <div class="Ab1_imageWrapper">
        <a href="/us/en/boot-{sku}/p/{sku}"><img src="https://img.test/{sku}?w=2048&amp;q=1"></a>
      </div>
      <header>
        <p class="Cd2_title"><span>14{sku}</span><span>Leather Boots</span></p>
        <span data-price-label="current"><span>{price}</span></span>
        <a href="/us/en/other-colour/p/99{sku}"></a>
        {before}
      </header>
    </div>"""


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def _parse(html: str):
    return get_scraper_for_store("DrMartens").parse_html(_soup(html), ["Womens", "Shoes"])


def test_a_marked_down_card_has_both_prices_and_a_plain_card_has_no_original() -> None:
    down, plain = _parse(_card("60", "$119.99", "$160.00") + _card("61", "$170.00"))

    assert (down.price_amount, down.original_price_amount) == (Decimal("119.99"), Decimal("160"))
    assert (plain.price_amount, plain.original_price_amount) == (Decimal("170"), None)


def test_a_card_gives_its_name_the_link_of_the_colour_shown_and_a_smaller_photo() -> None:
    [product] = _parse(_card("60", "$119.99"))

    assert product.item_name == "1460 Leather Boots"
    assert product.item_link == "https://www.drmartens.com/us/en/boot-60/p/60"
    assert product.item_image_links == ["https://img.test/60?w=1080&q=1"]


def test_the_saved_page_gives_the_grid_products_only_and_its_next_page() -> None:
    soup = _soup((FIXTURES / "womens-boots.html").read_text(encoding="utf-8"))
    scraper = get_scraper_for_store("DrMartens")
    products = scraper.parse_html(soup, ["Womens", "Shoes"])

    links = {p.item_link for p in products}
    assert len(links) == len(products) == 9
    assert len({a["href"] for a in soup.select('a[href*="/p/"]')}) > 9
    assert all(p.price_amount and p.item_image_links for p in products)
    assert sum(p.original_price_amount is not None for p in products) == 2
    assert scraper.next_page_url(soup, BOOTS) == f"{BOOTS}?page=2"


def test_a_next_link_to_another_place_or_an_earlier_page_is_not_followed() -> None:
    scraper = get_scraper_for_store("DrMartens")
    for href in (
        "/us/en/mens/boots/c/02010000?page=2",
        "/us/en/womens/boots/c/01010000?page=2&sort=price",
        "https://example.com/us/en/womens/boots/c/01010000?page=2",
        "/us/en/womens/boots/c/01010000?page=1",
    ):
        link = _soup(f'<a aria-label="Next page" href="{href}"></a>')

        assert scraper.next_page_url(link, BOOTS) is None, href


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


async def test_paging_opens_each_next_address_adds_shoes_and_stops_at_the_end() -> None:
    more = '<a aria-label="Next page" href="?page=2"></a>'
    page = _Page(
        {BOOTS: _card("60", "$110.00") + more, f"{BOOTS}?page=2": _card("61", "$150.00")}
    )

    products = await get_scraper_for_store("DrMartens").scrape(
        page, BOOTS, ["Kids"], page_wait_seconds=0, scroll_delay_seconds=0, max_pages=5
    )

    assert [p.item_link.rsplit("/", 1)[1] for p in products] == ["60", "61"]
    assert all(p.tags == ["Kids", "Shoes"] for p in products)
    assert page.visited == [BOOTS, f"{BOOTS}?page=2"]


def _store() -> dict:
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    return next(s for s in stores if s["name"] == "DrMartens")


def test_robots_txt_allows_every_listed_page_and_its_next_pages() -> None:
    rules = Protego.parse((FIXTURES / "robots.txt").read_text(encoding="utf-8"))
    asked = [u + q for u in _store()["seed_urls"] for q in ("", "?page=2", "?page=5")]

    assert [u for u in asked if not rules.can_fetch(u, "ClothingAggregatorBot")] == []
    # The address a click on "Next page" asks.
    assert not rules.can_fetch(
        "https://www.drmartens.com/api/products/query", "ClothingAggregatorBot"
    )


def test_listed_pages_are_shoe_pages_with_one_gender_or_kids_tag() -> None:
    urls = _store()["seed_urls"]
    extractor, normalizer = TagExtractor(), TagNormalizer()
    genders = {"womens": "Womens", "mens": "Mens", "kids": "Kids", "unisex": "Unisex"}

    assert len(set(urls)) == len(urls) == 17
    assert len(urls) * _store()["max_pages"] <= 500
    for url in urls:
        section = url.removeprefix(SITE).split("/")[0]
        tags = set(normalizer.normalize(extractor.extract(url=url))) | {"Shoes"}
        assert tags & set(genders.values()) == {genders[section]}, url
        assert tags <= {*genders.values(), "Shoes", "Toddler", "Baby"}, url
