"""Mack Weldon parser, paging and tag tests (offline: saved cards, hand-made cards, robots.txt)."""

import asyncio
import json
from decimal import Decimal
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from protego import Protego

from get_store_url_and_tags.scraping.card_scraper import CardScraper
from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.tagging import TagExtractor, TagNormalizer

STORES = Path(__file__).parent.parent / "config" / "stores.json"
FIXTURES = Path(__file__).parent / "fixtures" / "mackweldon"
SITE = "https://mackweldon.com/collections/"
FILES = "https://mackweldon.com/cdn/shop/files/"


def _store() -> dict:
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    return next(s for s in stores if s["name"] == "MackWeldon")


def _saved(name: str) -> BeautifulSoup:
    return BeautifulSoup((FIXTURES / f"{name}.html").read_text(encoding="utf-8"), "html.parser")


def _scraper():
    return get_scraper_for_store("MackWeldon")


def _card(handle: str, name: str, price: str = "$10", was: str = "") -> str:
    before = f'<s class="product-card__priceBox__price --compare-at">{was}</s>' if was else ""
    return f"""
    <div class="product-card">
      <h3 class="product-card__title">{name}</h3>
      <a href="https://mackweldon.com/products/{handle}?color=Night+Sky">
        <img class="product-card__productImage" src="//mackweldon.com/cdn/shop/files/{handle}.png">
      </a>
      <div class="product-card__priceBox">
        <span class="product-card__priceBox__price">{price}</span>
        <template><s class="product-card__priceBox__price --compare-at"></s></template>{before}
      </div>
    </div>"""


def _parse(html: str):
    return _scraper().parse_html(BeautifulSoup(html, "html.parser"), [])


def test_the_saved_page_gives_every_product() -> None:
    products = _scraper().parse_html(_saved("t-shirts"), ["Tops"])

    assert len(products) == 11
    second = products[1]
    assert (second.item_name, second.price, second.item_link) == (
        "SILVER Crew Neck T-Shirt",
        "$58",
        "https://mackweldon.com/products/silver-crew-neck-t-shirt",
    )
    assert second.original_price_amount is None
    assert second.item_image_links == [
        f"{FILES}Silver-Crew-Neck-T-shirt_Pebble-Heather_M01T12-PPLH.png?v=1790872501&width=650",
        f"{FILES}SILVER_Crew_Neck_T-Shirt_2.jpg?v=1782912613&width=650",
    ]
    assert all(p.item_image_links and p.price_amount for p in products)


def test_a_marked_down_card_gives_the_drawn_price_not_the_hidden_one() -> None:
    """The saved pack cards also hold the server's hidden copy, with $91.80 and $176."""
    products = _scraper().parse_html(_saved("marked-down"), [])

    assert [(p.price_amount, p.original_price_amount) for p in products] == [
        (Decimal("108.30"), Decimal("114")),
        (Decimal("205.20"), Decimal("216")),
    ]


def test_a_card_with_one_price_gives_no_original_price() -> None:
    down, plain = _parse(_card("aa", "Short", "$39.99", was="$98") + _card("bb", "Short"))

    assert (down.price_amount, down.original_price_amount) == (Decimal("39.99"), Decimal("98"))
    assert (plain.price_amount, plain.original_price_amount) == (Decimal("10"), None)
    assert plain.item_link == "https://mackweldon.com/products/bb"


def test_a_card_that_was_not_drawn_is_read_from_the_servers_copy() -> None:
    card = _card("aa", "Short", price="").replace(
        "</a>",
        '</a><div x-show="!product"><div class="product-card__priceBox">'
        '<span class="product-card__priceBox__price">$12</span></div></div>',
    )

    assert _parse(card)[0].price == "$12"


def test_a_gift_card_and_a_pack_builder_are_not_products() -> None:
    cards = _card("gift-card", "Gift Card") + _card("tshirt-quantities-bundle-product", "Bundle")

    assert _parse(cards) == []


def test_paging_follows_the_next_number_and_stops_at_the_last_page() -> None:
    url = SITE + "t-shirts"
    soup = _saved("t-shirts")
    links = BeautifulSoup(
        '<a class="js-page-link" href="/collections/t-shirts?page=1">1</a>', "html.parser"
    )

    assert _scraper().next_page_url(soup, url) == url + "?page=2"
    assert _scraper().next_page_url(links, url + "?page=2") is None


def _scrape(monkeypatch, slug: str, name: str, was: str) -> list[str]:
    """The tags from scrape() on one hand-made page, with the tags discovery reads from the address."""

    async def fake(self, page, url, page_tags, *args, **kwargs):
        soup = BeautifulSoup(_card("aa", name, was=was), "html.parser")
        return self.parse_html(soup, page_tags)

    monkeypatch.setattr(CardScraper, "scrape", fake)
    tags = TagNormalizer().normalize(TagExtractor().extract(SITE + slug))
    [product] = asyncio.run(_scraper().scrape(None, SITE + slug, tags))
    assert product.categories == [{"url": SITE + slug, "tags": product.tags}]
    return sorted(product.tags)


@pytest.mark.parametrize(
    ("slug", "name", "was", "expected"),
    [
        ("sweaters", "ACE Women’s Crew Neck Sweatshirt", "", ["Sweaters", "Womens"]),
        ("accessories", "3-Pack SILVER Extended Crew Dress Sock", "", ["Accessories", "Mens"]),
        ("underwear", "18-Hour Jersey Trunk", "", ["Mens", "Underwear"]),
        ("undershirts", "AIRKNITˣ Cotton V-Neck Undershirt", "", ["Mens", "Tops", "Underwear"]),
        ("swim", "Swim Board Short", "", ["Mens", "Shorts", "Swimwear"]),
        ("apparel-packs", "ACE Hoodie Sweat Set", "", ["Mens", "Sets"]),
        ("button-ups", "Tech Linen Button Up", "", ["Mens", "Tops"]),
        ("pants", "2-Pack ACE Sweatpant", "", ["Bottoms", "Mens"]),
        ("sale", '2-Pack ACE Sweatshorts 7"', "$99", ["Mens", "Sale", "Shorts"]),
        ("everything-but-markdowns", "Ion Weekender", "", ["Accessories", "Mens"]),
        ("everything-but-markdowns", "Holiday Gift Pack", "", ["Mens"]),
    ],
)
def test_each_product_gets_the_group_and_type(monkeypatch, slug, name, was, expected) -> None:
    assert _scrape(monkeypatch, slug, name, was) == expected


def test_a_page_of_another_group_keeps_its_group(monkeypatch) -> None:
    assert _scrape(monkeypatch, "kids", "Crew Neck T-Shirt", "") == ["Kids", "T-Shirts"]
    assert _scrape(monkeypatch, "womens", "Crew Neck T-Shirt", "") == ["T-Shirts", "Womens"]


def test_every_listed_page_gets_a_tag_and_is_allowed_by_the_saved_robots_rules() -> None:
    """Discovery skips a listed page whose address gives no tag."""
    rules = Protego.parse((FIXTURES / "robots.txt").read_text(encoding="utf-8"))
    pages = _store()["category_allow_list"]

    assert pages
    assert len(pages) == len(set(pages))
    for url in pages:
        assert url.startswith(SITE)
        assert TagNormalizer().normalize(TagExtractor().extract(url)), url
        assert rules.can_fetch(url, "ClothingAggregatorBot"), url
    assert rules.can_fetch(SITE + "sale?page=2", "ClothingAggregatorBot")
