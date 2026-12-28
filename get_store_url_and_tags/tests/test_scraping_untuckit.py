"""UNTUCKit parser, paging and tag tests (offline: a saved page, hand-made cards, robots.txt)."""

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
FIXTURES = Path(__file__).parent / "fixtures" / "untuckit"
SITE = "https://www.untuckit.com/collections/"
FILES = "https://cdn.shopify.com/s/files/1/0129/1072/files/"
BLANK = "data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw=="


def _store() -> dict:
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    return next(s for s in stores if s["name"] == "UNTUCKit")


def _card(handle: str, name: str, price: str, sale: str = "", lazy: bool = False) -> str:
    now = f'<div class="product-price-v2__sale-price"><span class="product-price-v2__money">{sale}</span></div>'
    front = f"{FILES}{handle}-1_540x.jpg?v=1"
    source = f'src="{BLANK}" data-src="{front}"' if lazy else f'src="{front}"'
    return f"""
    <div class="boost-pfs-filter-product-item">
      <img class="boost-pfs-filter-product-item-main-image" {source}
           data-img-flip-src="//www.untuckit.com/cdn/shop/files/{handle}-2_540x.jpg?v=2">
      <a class="boost-pfs-filter-product-item-title"
         href="/collections/sale/products/{handle}#">{name}</a>
      <div class="product-price-v2__regular-price">
        <span class="product-price-v2__money">{price}</span></div>
      {now if sale else ""}
      <p>Extra 20% off auto-applies in cart</p><p>* Price on 11/24/26</p>
    </div>"""


def _page(cards: str, total: int) -> BeautifulSoup:
    head = f'<span class="boost-pfs-filter-total-product">{total} Products</span>'
    return BeautifulSoup(head + cards, "html.parser")


def _cards(count: int, first: int = 0) -> str:
    return "".join(_card(f"p{i}", f"P{i} Shirt", "$10") for i in range(first, first + count))


def _scraper():
    return get_scraper_for_store("UNTUCKit")


def test_the_saved_page_gives_every_product() -> None:
    soup = BeautifulSoup((FIXTURES / "polos.html").read_text(encoding="utf-8"), "html.parser")

    products = _scraper().parse_html(soup, ["Tops"])

    assert len(products) == 19
    first = products[0]
    assert (first.item_name, first.price, first.color_name) == (
        "Classic Cotton Pique Long-Sleeve Polo",
        "$79.50",
        "Navy",
    )
    assert first.item_link == "https://www.untuckit.com/products/wadsworth-navy-blazer"
    assert all(len(p.item_image_links) == 2 for p in products)


def test_a_marked_down_card_has_both_prices_and_a_plain_card_has_one() -> None:
    cards = _card("aa", "Aa Shirt", "$89.50", sale="$64.50") + _card("bb", "Bb Shirt", "$99")

    down, plain = _scraper().parse_html(_page(cards, 2), [])

    assert (down.price_amount, down.original_price_amount) == (Decimal("64.50"), Decimal("89.50"))
    assert down.price == "$89.50 $64.50"
    assert (plain.price, plain.original_price_amount) == ("$99", None)


@pytest.mark.parametrize("lazy", [False, True])
def test_photos_of_a_loaded_and_a_waiting_card_and_the_plain_link(lazy: bool) -> None:
    [product] = _scraper().parse_html(_page(_card("cc", "Cc Shirt", "$10", lazy=lazy), 1), [])

    shop = "https://www.untuckit.com/cdn/shop/files/"
    assert product.item_image_links == [f"{shop}cc-1_900x.jpg?v=1", f"{shop}cc-2_900x.jpg?v=2"]
    assert product.item_link == "https://www.untuckit.com/products/cc"


def test_a_gift_card_and_an_advert_are_not_products() -> None:
    advert = '<div class="boost-pfs-filter-product-item"><img src="x.jpg"></div>'
    cards = advert + _card("digital-gift-card", "Digital Gift Card", "$50")

    assert _scraper().parse_html(_page(cards, 2), []) == []


def _next(cards: int, total: int, url: str = SITE + "sale", already: int = 0) -> str | None:
    scraper = _scraper()
    soup = _page(_cards(cards, first=already), total)
    if already:
        scraper.parse_html(_page(_cards(already), total), [])
    scraper.parse_html(soup, [])
    return scraper.next_page_url(soup, url)


def test_paging_goes_on_until_the_stated_count_is_read() -> None:
    assert _next(70, 113) == SITE + "sale?page=2"
    assert _next(43, 198, SITE + "sale?page=2", already=70) == SITE + "sale?page=3"
    assert _next(43, 113, SITE + "sale?page=2", already=70) is None
    assert _next(19, 19) is None


def test_page_two_is_skipped_when_the_site_has_already_loaded_it() -> None:
    assert _next(140, 198) == SITE + "sale?page=3"


def test_a_category_with_no_products_is_a_normal_end() -> None:
    assert _scraper().is_normal_end(_page("", 0))
    assert not _scraper().is_normal_end(_page("", 5))
    assert _scraper().next_page_url(_page("", 0), SITE + "sale") is None


def _scrape(monkeypatch, slug: str, names: list[str]) -> list[list[str]]:
    """The tags from scrape() on one hand-made page, with the tags discovery reads from the address."""
    cards = "".join(_card(f"p{i}", name, "$10") for i, name in enumerate(names))

    async def fake(self, page, url, page_tags, *args, **kwargs):
        return self.parse_html(_page(cards, len(names)), page_tags)

    monkeypatch.setattr(CardScraper, "scrape", fake)
    tags = TagNormalizer().normalize(TagExtractor().extract(SITE + slug))
    products = asyncio.run(_scraper().scrape(None, SITE + slug, tags))
    assert all(p.categories == [{"url": SITE + slug, "tags": p.tags}] for p in products)
    return [sorted(p.tags) for p in products]


@pytest.mark.parametrize(
    ("slug", "name", "expected"),
    [
        ("pants", "Traveler Tech Pants", ["Bottoms", "Mens"]),
        ("womens-shirts", "Antonia Shirt", ["Tops", "Womens"]),
        ("womens-collection", "Poplin Taylor Shirtdress", ["Dresses", "Womens"]),
        ("womens-collection", "Liza Belted Midi Skirt", ["Skirts", "Womens"]),
        ("womens-sale", "Romy Dress - FINAL SALE", ["Dresses", "Sale", "Womens"]),
        ("sale", "UNTUCKit Denim - FINAL SALE", ["Jeans", "Mens", "Sale"]),
        ("sale", "Performance Quarter-Zip - FINAL SALE", ["Mens", "Sale", "Sweaters"]),
        ("shop-all-mens", "Double Stitch Leather Belt", ["Accessories", "Mens"]),
        ("shoes-accessories", "Striped Socks", ["Accessories", "Mens"]),
        ("shoes-accessories", "Leather Lace-Up Sneakers", ["Mens", "Shoes"]),
    ],
)
def test_each_product_gets_the_gender_and_type(monkeypatch, slug, name, expected) -> None:
    assert _scrape(monkeypatch, slug, [name]) == [expected]


def test_every_listed_page_is_allowed_by_the_saved_robots_rules() -> None:
    rules = Protego.parse((FIXTURES / "robots.txt").read_text(encoding="utf-8"))
    pages = _store()["category_allow_list"]

    assert pages
    assert len(pages) == len(set(pages))
    assert all(url.startswith(SITE) for url in pages)
    assert all(rules.can_fetch(url, "ClothingAggregatorBot") for url in pages)
    assert rules.can_fetch(SITE + "sale?page=2", "ClothingAggregatorBot")
