"""Saucony parser and paging tests (offline: a saved page, hand-made cards, robots.txt)."""

import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from bs4 import BeautifulSoup
from protego import Protego

from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.tagging import TagExtractor, TagNormalizer

STORES = Path(__file__).parent.parent / "config" / "stores.json"
FIXTURES = Path(__file__).parent / "fixtures" / "saucony"
SITE = "https://www.saucony.com/en/"
WOMENS = f"{SITE}all-womens-shoes/"
NEXT = f"{WOMENS}?start=48&sz=48&format=load-more"


def _card(sku: str, price: str, regular: str = "") -> str:
    label = "Sale Price" if regular else "price"
    standard = (
        '<span class="product-standard-price">'
        f'<span class="visually-hidden">Regular Price</span>{regular}</span>'
        if regular
        else ""
    )
    return f"""
    <li><div class="product-tile" data-itemid="{sku}">
      <div class="image-callout-badges"><img src="https://img.test/badge-{sku}.png"></div>
      <div class="main-image">
        <img src="https://img.test/{sku}-src"
          data-main-image-url="https://img.test/{sku}-front"
          data-alt-image-url="https://img.test/{sku}-side">
      </div>
      <a class="name-link" href="/en/shoe/{sku}.html?dwvar_{sku}_color=S1">
        Women's Shoe {sku} </a>
      <div class="product-pricing"><span class="product-sales-price">
        <span class="visually-hidden">{label}</span>{price}</span>{standard}</div>
    </div></li>"""


def _grid(*cards: str, next_url: str = "") -> str:
    more = f'<a class="load-more-cta" data-grid-url="{next_url}"></a>' if next_url else ""
    return f'<ul id="search-result-items">{"".join(cards)}</ul>{more}'


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def _parse(html: str):
    return get_scraper_for_store("Saucony").parse_html(_soup(html), ["Womens", "Shoes"])


def test_a_marked_down_card_has_both_prices_and_a_plain_card_has_no_original() -> None:
    down, plain = _parse(_grid(_card("60W", "$114.95", "$145.00"), _card("61W", "$180.00")))

    assert (down.price_amount, down.original_price_amount) == (Decimal("114.95"), Decimal("145"))
    assert down.price == "$145.00 $114.95"
    assert (plain.price_amount, plain.original_price_amount) == (Decimal("180"), None)
    assert plain.price == "$180.00"


def test_a_card_gives_its_name_its_link_without_the_colour_and_photos_but_no_badge() -> None:
    [product] = _parse(_grid(_card("60W", "$114.95")))

    assert product.item_name == "Women's Shoe 60W"
    assert product.item_link == "https://www.saucony.com/en/shoe/60W.html"
    assert product.item_image_links == [
        "https://img.test/60W-front",
        "https://img.test/60W-side",
    ]


def test_the_saved_page_gives_the_grid_products_only_and_its_next_cards() -> None:
    soup = _soup((FIXTURES / "womens-shoes.html").read_text(encoding="utf-8"))
    scraper = get_scraper_for_store("Saucony")
    products = scraper.parse_html(soup, ["Womens", "Shoes"])

    # The grid also holds a sale banner, and a carousel tile sits outside it.
    assert len({p.item_link for p in products}) == len(products) == 7
    assert len(soup.select("ul#search-result-items > li")) == 8
    assert soup.select_one("div.recommended-product-tile") is not None
    assert all(p.price_amount and p.item_image_links for p in products)
    assert not any("ProductBadges" in url for p in products for url in p.item_image_links)
    assert sum(p.original_price_amount is not None for p in products) == 2
    assert products[0].item_name == "Women's Endorphin Speed 6"
    assert scraper.next_page_url(soup, WOMENS) == NEXT


def test_a_button_for_another_place_or_earlier_cards_is_not_followed() -> None:
    scraper = get_scraper_for_store("Saucony")
    for url in (
        f"{SITE}all-mens-shoes/?start=48&sz=48&format=load-more",
        f"{WOMENS}?start=48&sz=48&srule=price",
        "https://example.com/en/all-womens-shoes/?start=48&sz=48",
        f"{WOMENS}?start=0&sz=48",
    ):
        button = _soup(f'<a class="load-more-cta" data-grid-url="{url}"></a>')

        assert scraper.next_page_url(button, WOMENS) is None, url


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


async def test_paging_opens_the_next_cards_adds_shoes_and_stops_at_the_end() -> None:
    page = _Page(
        {
            WOMENS: _grid(_card("60W", "$110.00"), next_url=NEXT),
            # The same style in another colour comes again: it is kept once.
            NEXT: _grid(_card("60W", "$110.00"), _card("61W", "$150.00")),
        }
    )

    products = await get_scraper_for_store("Saucony").scrape(
        page, WOMENS, ["Womens"], page_wait_seconds=0, scroll_delay_seconds=0, max_pages=5
    )

    assert [p.item_link.rsplit("/", 1)[1] for p in products] == ["60W.html", "61W.html"]
    assert all(p.tags == ["Womens", "Shoes"] for p in products)
    assert page.visited == [WOMENS, NEXT]


def _store() -> dict:
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    return next(s for s in stores if s["name"] == "Saucony")


def test_robots_txt_allows_every_listed_page_and_its_next_cards() -> None:
    rules = Protego.parse((FIXTURES / "robots.txt").read_text(encoding="utf-8"))
    queries = ("", "?start=48&sz=48&format=load-more", "?start=192&sz=48&format=load-more")
    asked = [u + q for u in _store()["category_allow_list"] for q in queries]

    assert [u for u in asked if not rules.can_fetch(u, "ClothingAggregatorBot")] == []


def test_listed_pages_are_shoe_pages_with_a_gender_or_kids_tag() -> None:
    urls = _store()["category_allow_list"]
    extractor, normalizer = TagExtractor(), TagNormalizer()

    assert len(set(urls)) == len(urls) == 8
    assert len(urls) * _store()["max_pages"] <= 500
    for url in urls:
        # Discovery drops an address outside the path of the homepage.
        assert url.startswith(_store()["homepage"]), url
        tags = set(normalizer.normalize(extractor.extract(url=url)))
        section = url.removeprefix(SITE)
        expected = "Womens" if "womens" in section else "Mens" if "mens" in section else "Kids"
        assert {expected, "Shoes"} <= tags, url
        assert tags <= {expected, "Shoes", "Unisex", "Boys", "Girls"}, url
