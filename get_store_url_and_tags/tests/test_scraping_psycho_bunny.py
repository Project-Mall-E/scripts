"""Psycho Bunny parser, paging and tag tests (offline: saved cards, hand-made cards, robots.txt)."""

import json
from decimal import Decimal
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from protego import Protego

from get_store_url_and_tags.discovery.pipeline import tag_urls
from get_store_url_and_tags.models import DiscoveredURL
from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.tagging import TagExtractor, TagNormalizer

STORES = Path(__file__).parent.parent / "config" / "stores.json"
FIXTURES = Path(__file__).parent / "fixtures" / "psychobunny"
SITE = "https://www.psychobunny.com/collections/"
PRODUCTS = "https://www.psychobunny.com/products/"
FILES = "https://www.psychobunny.com/cdn/shop/files/"


def _store() -> dict:
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    return next(s for s in stores if s["name"] == "PsychoBunny")


def _saved(name: str) -> BeautifulSoup:
    return BeautifulSoup((FIXTURES / f"{name}.html").read_text(encoding="utf-8"), "html.parser")


def _scraper():
    return get_scraper_for_store("PsychoBunny")


def _card(handle: str, name: str, tags: str = "", now: str = "$10.00", was: str = "") -> str:
    """A grid card as the site draws it: a "Regular price" block and a marked-down block, of
    which the class "on-sale" shows the second."""
    state = "on-sale" if was else ""
    return f"""
    <li><div data-product-id="1" data-product-tags="{tags}">
      <h3><a href="/collections/polos/products/{handle}?variant=1">{name}</a></h3>
      <div sub-section-id="product-card-price" class="{state}">
        <div><span>Regular price</span><span>{was or now}</span></div>
        <div><span>New net price</span><span>{now}</span>
          <span>Regular price</span><span><s>{was or now}</s></span></div>
      </div>
    </div></li>"""


def _parse(cards: str, page_tags: list[str] | None = None):
    soup = BeautifulSoup(f'<ul id="product-grid">{cards}</ul>', "html.parser")
    return _tagged(_scraper(), soup, page_tags or [])


def _tagged(scraper, soup: BeautifulSoup, page_tags: list[str]):
    """What `scrape` gives for one loaded page."""
    products = scraper.parse_html(soup, page_tags)
    for product in products:
        scraper.tag_product(product, page_tags)
    return products


def test_the_saved_page_gives_every_grid_product_and_no_menu_card() -> None:
    """The saved page also holds a menu card and a card of the recommendation grid."""
    soup = _saved("polos-last-page")
    assert len(soup.select("main-product")) == 2

    products = _tagged(_scraper(), soup, ["Tops"])

    assert len(products) == 15
    first = products[0]
    assert (first.item_name, first.price, first.item_link) == (
        "Men's lenny interlock polo",
        "$118.00",
        f"{PRODUCTS}mens-lenny-interlock-polo-mt0100280-049-ecru",
    )
    assert first.original_price_amount is None
    assert first.tags == ["Mens", "Tops"]
    assert first.item_image_links == [
        f"{FILES}D2GRP1_947.webp?v=1794859526&width=1080",
        f"{FILES}MT0100280-ECRU_2.webp?v=1790863899&width=1080",
    ]
    assert all(p.item_image_links and p.price_amount and p.sizes for p in products)


def test_saved_marked_down_cards_give_both_prices() -> None:
    products = _tagged(_scraper(), _saved("sale"), ["Sale"])

    assert [(p.price_amount, p.original_price_amount) for p in products] == [
        (Decimal("64.00"), Decimal("138.00")),
        (Decimal("44.00"), Decimal("70.00")),
        (Decimal("72.00"), Decimal("178.00")),
        (Decimal("52.00"), Decimal("128.00")),
    ]
    assert products[2].tags == ["Mens", "Outerwear", "Sale"]


def test_a_card_with_one_price_gives_no_original_price() -> None:
    plain, same, down = _parse(
        _card("a", "A polo", now="$98.00")
        + _card("b", "B polo", now="$40.00", was="$40.00")
        + _card("c", "C polo", now="$44.00", was="$70.00"),
        ["Sale"],
    )

    assert (plain.price_amount, plain.original_price_amount) == (Decimal("98.00"), None)
    assert (same.price_amount, same.original_price_amount) == (Decimal("40.00"), None)
    assert (down.price_amount, down.original_price_amount) == (Decimal("44.00"), Decimal("70.00"))
    # The page is a sale page, and only the marked-down product is on sale.
    assert ["Sale" in p.tags for p in (plain, same, down)] == [False, False, True]


@pytest.mark.parametrize(
    ("name", "tags", "page_tags", "expected"),
    [
        ("Mens polo", "department:Mens,category:Polos", [], ["Mens", "Tops"]),
        ("Clara dress", "department:Womens,category:Dresses", [], ["Womens", "Dresses"]),
        ("Grady tee", "department:Kids,category:Tees", ["Mens"], ["Kids", "T-Shirts"]),
        (
            "Psycho bunny plush",
            "department:Kids,department:Mens,department:Womens,category:Novelty",
            ["Accessories"],
            ["Kids", "Mens", "Womens", "Accessories"],
        ),
        ("Kids swim trunk", "category:Swimwear", [], ["Kids", "Swimwear"]),
        ("Womens pique polo", "", ["Tops"], ["Womens", "Tops"]),
        ("Disc keychain", "", ["Accessories"], ["Mens", "Accessories"]),
        ("Men's polo", "", ["Womens", "Tops"], ["Mens", "Tops"]),
        (
            "Mens sport sock",
            "department:Mens,category:Footwear",
            [],
            ["Mens", "Accessories"],
        ),
        ("Mens knit slides", "department:Mens,category:Footwear", [], ["Mens", "Shoes"]),
        ("Mens 3 pack boxer brief", "department:Mens", [], ["Mens", "Underwear"]),
        # A polo page also holds graphic tees; the card's own category wins.
        ("Mens graphic tee", "department:Mens,category:Tees", ["Tops"], ["Mens", "T-Shirts"]),
    ],
)
def test_a_card_gives_its_own_gender_and_type(name, tags, page_tags, expected) -> None:
    (product,) = _parse(_card("x", name, tags), page_tags)

    assert product.tags == expected


def test_size_labels_drop_the_stores_numbers_and_a_disabled_button_is_sold_out() -> None:
    buttons = "".join(
        f'<button class="single-variant-button" {state}>{label}</button>'
        for label, state in (("2/XXS", "disabled"), ("3 - XS", ""), ("XS/5-6", ""), ("2T", ""))
    )
    card = _card("x", "A polo").replace(
        "</div></li>",
        f'<div sub-section-id="product-card-size-variants">{buttons}</div></div></li>',
    )

    (product,) = _parse(card)

    assert product.sizes == [
        {"label": "XXS", "in_stock": False},
        {"label": "XS", "in_stock": True},
        {"label": "2T", "in_stock": True},
    ]


def test_a_gift_box_and_a_promotion_tile_are_not_products() -> None:
    tile = '<li><h3><a href="/collections/perfect-duo">Buy 2</a></h3></li>'

    assert _parse(tile + _card("box", "Psycho bunny regular holo gift box")) == []


def test_paging_follows_the_next_page_and_stops_at_the_last() -> None:
    scraper = _scraper()

    assert scraper.next_page_url(_saved("sale"), f"{SITE}sale") == f"{SITE}sale?page=2"
    assert scraper.next_page_url(_saved("polos-last-page"), f"{SITE}polos?page=4") is None
    assert scraper.next_page_url(BeautifulSoup("<html></html>", "html.parser"), SITE) is None


def test_the_listed_pages_are_allowed_by_robots_and_are_not_skipped() -> None:
    rules = Protego.parse((FIXTURES / "robots.txt").read_text(encoding="utf-8"))
    pages = _store()["category_allow_list"]

    assert len(pages) == len(set(pages))
    for url in pages:
        assert rules.can_fetch(url, "ClothingAggregatorBot"), url
    found = [DiscoveredURL(url=url, store_name="PsychoBunny") for url in pages]
    links = tag_urls(found, TagExtractor(), TagNormalizer())
    assert [link.url for link in links] == pages
    assert rules.can_fetch(f"{SITE}sale?page=2", "ClothingAggregatorBot")
