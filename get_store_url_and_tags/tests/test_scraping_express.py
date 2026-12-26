"""Tests for scraping.scrapers.express: prices, colors, images, paging, tags and the store entry."""

import json
from decimal import Decimal
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.tagging import TagExtractor, TagNormalizer

DRESSES = "https://www.express.com/womens-clothing/dresses/cat550007"
STORES = Path(__file__).parent.parent / "config" / "stores.json"
IMAGE = "https://images.express.com/is/image/expressfashion"


def _card(sku: str, name: str, prices: tuple[str, ...], color: str = "Black") -> str:
    href = f"/clothing/women/{name.lower().replace(' ', '-')}/pro/{sku}/color/{color}"
    spans = "".join(f"<span>{p}</span>" for p in prices)
    return f"""
    <div data-product-sku="{sku}">
      <a href="{href}"><img src="{IMAGE}/{sku}_f001?wid=361"></a>
      <div style="x"><label class="srOnly">0094_{sku}</label><img src="{IMAGE}/{sku}_s?wid=30"></div>
      <a data-product-id="{sku}" href="{href}">{name}<span class="srOnly"> .</span></a>
      <div class="price"><div class="srOnly">marked down</div>
        <p class="price__price">{spans}</p></div>
    </div>"""


def _parse(*cards: str):
    soup = BeautifulSoup("".join(cards), "html.parser")
    return get_scraper_for_store("Express").parse_html(soup, ["Womens", "Dresses"])


def test_marked_down_card_has_the_current_and_the_original_price() -> None:
    [product] = _parse(_card("0001", "Satin Dress", ("$88.00", "$35.20")))

    assert product.item_name == "Satin Dress"
    assert product.price == "$88.00 $35.20"
    assert product.price_amount == Decimal("35.20")
    assert product.original_price_amount == Decimal("88.00")


def test_card_with_one_price_has_no_original_price() -> None:
    [product] = _parse(_card("0002", "Knit Dress", ("$59.00",)))

    assert product.price_amount == Decimal("59.00")
    assert product.original_price_amount is None


def test_two_colors_are_one_product_with_a_link_without_spaces() -> None:
    [product] = _parse(
        _card("0003", "Wrap Dress", ("$70.00",), color="Racing Red"),
        _card("0003", "Wrap Dress", ("$70.00",), color="Pitch Black"),
    )

    assert product.item_link == "https://www.express.com/clothing/women/wrap-dress/pro/0003"


def test_a_color_card_with_no_price_does_not_hide_the_priced_one() -> None:
    products = _parse(
        _card("0005", "Tube Dress", (), color="Mocha"),
        _card("0005", "Tube Dress", ("$50.00",), color="Black"),
    )

    assert [p.price for p in products if p.price] == ["$50.00"]


def test_swatches_are_not_photos_and_give_no_description_words() -> None:
    [product] = _parse(_card("0004", "Slip Dress", ("$40.00",)))

    assert product.item_image_links == [f"{IMAGE}/0004_f001?wid=361"]
    assert not [word for word in product.item_descriptions if word.isdigit()]


def _pagination(*pages: int) -> BeautifulSoup:
    links = "".join(
        f'<a href="/womens-clothing/dresses/cat550007/page/{n}">{n}</a>' for n in pages
    )
    return BeautifulSoup(links, "html.parser")


@pytest.mark.parametrize(
    ("current_url", "links", "expected"),
    [
        (DRESSES, (2, 3, 14), f"{DRESSES}/page/2"),
        (f"{DRESSES}/page/2", (1, 3, 14), f"{DRESSES}/page/3"),
        (f"{DRESSES}/page/14", (1, 12, 13), None),
        (DRESSES, (), None),
    ],
)
def test_next_page_follows_the_page_number_links(current_url, links, expected) -> None:
    scraper = get_scraper_for_store("Express")
    assert scraper.next_page_url(_pagination(*links), current_url) == expected


def _listed_urls() -> list[str]:
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    return next(s for s in stores if s["name"] == "Express")["category_allow_list"]


def _tags(url: str, nav_text: str | None = None) -> list[str]:
    return TagNormalizer().normalize(TagExtractor().extract(url=url, nav_text=nav_text))


def test_every_listed_page_gets_a_clothing_type_tag() -> None:
    types = set(TagExtractor().rules["category"])
    untyped = [url for url in _listed_urls() if not types & set(_tags(url))]

    assert untyped == []


def test_listed_pages_leave_out_sale_gift_trend_and_accessory_pages() -> None:
    words = ("sale", "discount", "clearance", "gift", "trend", "whats-hot", "accessor")
    assert [u for u in _listed_urls() if any(w in u for w in words)] == []


@pytest.mark.parametrize(
    ("path", "nav_text", "expected"),
    [
        ("womens-clothing/dress-pants/cat2008", "Dress Pants", ["Womens", "Bottoms"]),
        ("mens-clothing/shirts/dress-shirts/cat5050340", "Dress Shirts", ["Mens", "Tops"]),
        ("mens-clothing/suiting/slim-fit-suits/cat1830007", "Slim Suits", ["Mens", "Suits"]),
        ("womens-clothing/dresses/cat550007", "Dresses", ["Womens", "Dresses"]),
        ("womens/swim-suits", "Swim Suits", ["Womens", "Swimwear"]),
        ("womens-clothing/dress/cat1", "Shirt Dress", ["Womens", "Dresses", "Tops"]),
    ],
)
def test_dress_pants_dress_shirts_and_suits_are_tagged(path, nav_text, expected) -> None:
    assert _tags(f"https://www.express.com/{path}", nav_text) == expected
