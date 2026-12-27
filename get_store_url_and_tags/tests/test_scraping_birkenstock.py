"""Birkenstock parser and paging tests (offline: hand-made cards and the saved robots.txt)."""

import base64
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from bs4 import BeautifulSoup
from protego import Protego

from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.tagging import TagExtractor, TagNormalizer

STORES = Path(__file__).parent.parent / "config" / "stores.json"
ROBOTS = Path(__file__).parent / "fixtures" / "birkenstock" / "robots.txt"
CLOGS = "https://www.birkenstock.com/us/men/shoes/clogs/"


def _block(colour: str, current: str, old: str = "", hidden: bool = False) -> str:
    inert = " inert" if hidden else ""
    before = f'<span class="b-price-item m-old">{old}</span>' if old else ""
    return f"""
    <div class="b-price" data-price-for="{colour}"{inert}>
      {before}<span class="b-price-item"><span class="b-sr_only">Price:</span> {current}</span>
      <span class="b-price-badge">-25%</span>
    </div>"""


def _card(style: str, *blocks: str) -> str:
    photo = f"https://www.birkenstock.com/dw/image/{style}.jpg?sw=490&sh=490&q=65"
    return f"""
    <div class="b-product_tile" data-pid="{style}">
      <a href="/us/arizona/{style}.html"></a>
      <div class="b-product_slider-track">
        <img src="/no-image.png" data-src="{photo}">
      </div>
      <div hidden><img data-src="https://www.birkenstock.com/dw/image/other-colour.jpg"></div>
      <h3 class="b-product_tile-title">Arizona {style}</h3>
      <div class="b-product_tile-aux_name">Suede Leather
        Taupe</div>
      <div data-tau="product_price">{"".join(blocks) or _block("default", "$50.00")}</div>
    </div>"""


def _button(url: str, previous: bool = False) -> str:
    wrapper = "b-load_more m-previous" if previous else "b-load_more"
    encoded = base64.b64encode(url.encode()).decode()
    return f'<div class="{wrapper}"><button data-history-url="{encoded}"></button></div>'


def _parse(html: str):
    soup = BeautifulSoup(html, "html.parser")
    return get_scraper_for_store("Birkenstock").parse_html(soup, ["Mens", "Shoes"])


def test_only_the_shown_colours_price_block_is_read() -> None:
    down, plain = _parse(
        _card("a1", _block("default", "$120.00", "$160.00"), _block("9", "$10.00", hidden=True))
        + _card("b2", _block("default", "$80.00"), _block("9", "$40.00", "$90.00", hidden=True))
    )

    assert (down.price, down.price_amount, down.original_price_amount) == (
        "$160.00 $120.00",
        Decimal("120.00"),
        Decimal("160.00"),
    )
    assert (plain.price_amount, plain.original_price_amount) == (Decimal("80.00"), None)


def test_name_link_image_and_a_promotion_tile() -> None:
    [product] = _parse(
        '<section class="b-product_tile" data-pid="promo"></section>' + _card("a1")
    )

    assert product.item_name == "Arizona a1 Suede Leather Taupe"
    assert product.item_link == "https://www.birkenstock.com/us/arizona/a1.html"
    assert product.item_image_links == [
        "https://www.birkenstock.com/dw/image/a1.jpg?sw=980&sh=980&q=65"
    ]


def _next(html: str, current: str = CLOGS) -> str | None:
    soup = BeautifulSoup(html, "html.parser")
    return get_scraper_for_store("Birkenstock").next_page_url(soup, current)


def test_the_next_page_is_the_later_page_of_the_same_category_only() -> None:
    second = f"{CLOGS}?start=24&sz=24"
    back = _button(f"{CLOGS}?start=0&sz=24", previous=True)

    assert _next(back + _button(f"{CLOGS}?start=48&sz=24"), second) == f"{CLOGS}?start=48&sz=24"
    assert _next(back, second) is None
    assert _next(_button(second), second) is None
    assert _next(_button("https://www.birkenstock.com/us/men/?start=24&sz=24")) is None
    assert _next(_button("https://example.com/us/men/shoes/clogs/?start=24&sz=24")) is None
    assert _next(_button(f"{CLOGS}?start=24&srule=priceAsc")) is None
    assert _next('<div class="b-load_more"><button data-history-url="%%"></button></div>') is None


class _Page:
    """A category of several pages, each opened by its address."""

    def __init__(self, *pages: list[str]):
        self.pages, self.opened = pages, []
        self.mouse = SimpleNamespace(wheel=self._nothing)

    async def _nothing(self, *args, **kwargs) -> None:
        return None

    async def goto(self, url, **kwargs):
        self.opened.append(url)
        return SimpleNamespace(status=200)

    async def wait_for_selector(self, selector, **kwargs) -> None:
        return None

    async def content(self) -> str:
        number = len(self.opened)
        more = _button(f"{CLOGS}?start={24 * number}&sz=24") if number < len(self.pages) else ""
        return "".join(_card(style) for style in self.pages[number - 1]) + more


async def _scrape(page: _Page, max_pages: int = 5):
    return await get_scraper_for_store("Birkenstock").scrape(
        page, CLOGS, ["Mens"], page_wait_seconds=0, scroll_delay_seconds=0, max_pages=max_pages
    )


async def test_paging_opens_each_address_once_and_stops_at_the_last_page() -> None:
    page = _Page(["1", "2"], ["3", "1"], ["4"])

    products = await _scrape(page)

    assert [p.item_link.rsplit("/", 1)[1] for p in products] == [
        "1.html",
        "2.html",
        "3.html",
        "4.html",
    ]
    assert page.opened == [CLOGS, f"{CLOGS}?start=24&sz=24", f"{CLOGS}?start=48&sz=24"]
    assert all(p.tags == ["Mens", "Shoes"] for p in products)


async def test_paging_stops_at_max_pages() -> None:
    page = _Page(["1"], ["2"], ["3"])

    assert len(await _scrape(page, max_pages=2)) == 2
    assert len(page.opened) == 2


def _store() -> dict:
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    return next(s for s in stores if s["name"] == "Birkenstock")


def test_robots_txt_allows_every_listed_page_and_its_next_page() -> None:
    rules = Protego.parse(ROBOTS.read_text(encoding="utf-8"))
    pages = [u + q for u in _store()["seed_urls"] for q in ("", "?start=24&sz=24")]

    assert [u for u in pages if not rules.can_fetch(u, "ClothingAggregatorBot")] == []
    # The request behind "Load more", which the parser must never make.
    ajax = "https://www.birkenstock.com/on/demandware.store/Sites-US-Site/en_US/Search-UpdateGrid"
    assert not rules.can_fetch(ajax, "ClothingAggregatorBot")


async def test_listed_pages_get_shoes_and_one_gender_or_kids() -> None:
    urls = _store()["seed_urls"]
    extractor, normalizer = TagExtractor(), TagNormalizer()
    expected = {
        "women": {"Womens"},
        "men": {"Mens"},
        "kids": {"Kids"},
        "big-kids": {"Kids"},
        "little-kids": {"Kids"},
    }

    assert len(set(urls)) == len(urls) == 37
    assert len(urls) * _store()["max_pages"] <= 500
    for url in urls:
        segments = url.removeprefix("https://www.birkenstock.com/us/").strip("/").split("/")
        tags = normalizer.normalize(extractor.extract(url=url))
        [product] = await get_scraper_for_store("Birkenstock").scrape(
            _Page(["1"]), url, tags, page_wait_seconds=0, scroll_delay_seconds=0
        )
        assert "Shoes" in product.tags, url
        assert {"Womens", "Mens", "Kids"} & set(product.tags) == expected[segments[0]], url
        other = set(product.tags) - {"Shoes", "Womens", "Mens", "Kids", "Girls", "Boys"}
        assert other == set(), url
