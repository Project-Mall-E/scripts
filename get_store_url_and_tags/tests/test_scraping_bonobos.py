"""Bonobos parser, paging and tag tests (offline: a saved grid, hand-made cards, robots.txt)."""

import asyncio
import json
from decimal import Decimal
from pathlib import Path

from bs4 import BeautifulSoup
from protego import Protego

from get_store_url_and_tags.scraping.card_scraper import CardScraper
from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.tagging import TagExtractor, TagNormalizer

STORES = Path(__file__).parent.parent / "config" / "stores.json"
FIXTURES = Path(__file__).parent / "fixtures" / "bonobos"
SITE = "https://bonobos.com/collections/"
PHOTO = "https://cdn.test/"


def _store() -> dict:
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    return next(s for s in stores if s["name"] == "Bonobos")


def _card(handle: str, name: str, price: str, compare: str = "") -> str:
    old = f'<span class="compare-at-price">{compare}</span>' if compare else ""
    return f"""
    <div class="product-card">
      <a class="product-card__link" href="/products/{handle}?color=navy">{name}</a>
      <div class="product-card__content constructor-card">
        <div class="card-gallery">
          <img src="{PHOTO}{handle}.jpg">
          <img src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAA"></div>
        <span class="product-card__title">{name}</span>
        <span class="custom-product-subtitle">Deep Navy</span>
        {old}<span class="price">{price}</span>
        <span class="price__discount-code-amount">$1.11</span>
      </div>
    </div>"""


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def _parse(html: str):
    return get_scraper_for_store("Bonobos").parse_html(_soup(html), ["Tops", "Mens"])


def _scrape(monkeypatch, slug: str, tags: list[str], names: list[str]):
    """Run scrape() on one hand-made page, with the browser left out."""
    html = "".join(_card(f"p{i}", name, "$10") for i, name in enumerate(names))

    async def fake(self, page, url, page_tags, *args, **kwargs):
        return self.parse_html(_soup(html), page_tags)

    monkeypatch.setattr(CardScraper, "scrape", fake)
    scraper = get_scraper_for_store("Bonobos")
    return asyncio.run(scraper.scrape(None, SITE + slug, tags))


def test_a_marked_down_card_has_both_prices_and_the_code_price_is_not_read() -> None:
    down, plain = _parse(_card("aa", "Aa Shirt", "$70", "$89") + _card("bb", "Bb Shirt", "$99"))

    assert (down.price_amount, down.original_price_amount) == (Decimal("70"), Decimal("89"))
    assert down.price == "$89 $70"
    assert (plain.price, plain.original_price_amount) == ("$99", None)


def test_a_card_gives_name_colour_link_without_query_and_no_placeholder_photo() -> None:
    [product] = _parse(_card("oxford-navy", "Everyday Oxford Shirt", "$89"))

    assert product.item_name == "Everyday Oxford Shirt"
    assert product.color_name == "Deep Navy"
    assert product.item_link == "https://bonobos.com/products/oxford-navy"
    assert product.item_image_links == [f"{PHOTO}oxford-navy.jpg"]
    assert {"navy", "oxford"} <= set(product.item_descriptions)


def test_a_gift_card_and_a_card_outside_the_search_grid_are_not_read() -> None:
    other = '<div class="product-card"><span class="product-card__title">Other</span></div>'
    gift = _card("bonobos-digital-gift-card", "Digital Gift Card", "$50")

    assert [p.item_name for p in _parse(other + gift + _card("cc", "Cc Shirt", "$5"))] == [
        "Cc Shirt"
    ]


def test_a_card_with_only_placeholder_images_is_not_read() -> None:
    bare = _card("dd", "Dd Shirt", "$5").replace(f"{PHOTO}dd.jpg", "data:image/gif;base64,AA")

    assert [p.item_name for p in _parse(bare + _card("ee", "Ee Shirt", "$6"))] == ["Ee Shirt"]


def test_the_saved_grid_gives_its_products() -> None:
    soup = _soup((FIXTURES / "casual-shirts.html").read_text(encoding="utf-8"))
    products = get_scraper_for_store("Bonobos").parse_html(soup, ["Tops", "Mens"])

    assert len(products) == 6
    waffle = next(p for p in products if p.item_name == "Waffle Button Down Shirt")
    assert waffle.color_name == "Forest Green"
    assert waffle.price == "$89 $70"
    assert (
        waffle.item_link == "https://bonobos.com/products/waffle-button-down-shirt-forest-green-0"
    )
    assert all(p.item_image_links and "data:" not in p.item_image_links[0] for p in products)


def test_the_page_control_gives_the_next_page_until_the_last() -> None:
    scraper = get_scraper_for_store("Bonobos")

    def control(text: str) -> BeautifulSoup:
        return _soup(f'<nav class="pagination"><span>{text}</span></nav>')

    url = f"{SITE}casual-shirts"
    assert scraper.next_page_url(control("1 of 3"), url) == f"{url}?page=2"
    assert scraper.next_page_url(control("2 of 3"), f"{url}?page=2") == f"{url}?page=3"
    assert scraper.next_page_url(control("3 of 3"), f"{url}?page=3") is None
    assert scraper.next_page_url(_soup(""), url) is None


def test_only_a_grid_with_no_results_is_a_normal_empty_page() -> None:
    scraper = get_scraper_for_store("Bonobos")
    grid = '<ul class="constructor-product-grid" data-cnstrc-num-results="{}"></ul>'

    assert scraper.is_normal_end(_soup(grid.format(0)))
    assert not scraper.is_normal_end(_soup(grid.format(12)))
    assert not scraper.is_normal_end(_soup(""))


def test_a_page_with_no_clothing_type_takes_it_from_each_name(monkeypatch) -> None:
    jacket, hat = _scrape(monkeypatch, "final-sale", ["Sale", "Mens"], ["Golf Jacket", "Cap"])

    assert jacket.tags == ["Mens", "Outerwear", "Sale"]
    assert jacket.categories == [{"url": f"{SITE}final-sale", "tags": jacket.tags}]
    assert set(hat.tags) == {"Mens", "Sale"}


def test_the_swim_and_shorts_page_gives_each_product_one_of_the_two(monkeypatch) -> None:
    tags = ["Mens", "Swimwear", "Shorts", "Sale"]
    swim, shorts = _scrape(
        monkeypatch, "sale-shorts-swim", tags, ["Riviera Swim Trunks", "Nomad Short"]
    )

    assert set(swim.tags) == {"Mens", "Swimwear", "Sale"}
    assert set(shorts.tags) == {"Mens", "Shorts", "Sale"}


def test_every_listed_page_and_its_next_pages_are_allowed_by_robots_txt() -> None:
    robots = Protego.parse((FIXTURES / "robots.txt").read_text(encoding="utf-8"))
    store = _store()

    assert store["default_gender"] == "Mens"
    for url in store["category_allow_list"]:
        for address in (url, f"{url}?page=2"):
            assert robots.can_fetch(address, "ClothingAggregatorBot"), address
        tags = TagNormalizer().normalize(TagExtractor().extract(url=url))
        assert tags, url  # discovery drops a page with no tag
