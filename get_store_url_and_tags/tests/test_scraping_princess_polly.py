"""Princess Polly: product tiles (names, prices, one image per photo) and ?page=N paging."""

from decimal import Decimal
from pathlib import Path

from bs4 import BeautifulSoup

from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store

FIXTURE = Path(__file__).parent / "fixtures" / "princesspolly" / "collections-new.html"
CATEGORY = "https://us.princesspolly.com/collections/new"
# Three discounted tiles, then two full-price tiles.
SALE_FIXTURE = FIXTURE.with_name("collections-sale.html")


def _scraper():
    scraper = get_scraper_for_store("PrincessPolly")
    assert scraper is not None
    return scraper


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def _tile(name: str, price: str, handle: str) -> str:
    return (
        '<div class="product-tile"><div class="product-tile__info"><h3>'
        f'<a class="product-tile__name" href="/products/{handle}">{name}</a></h3>'
        f'<span class="product-tile__price" data-product-price="">{price}</span>'
        '<span class="product-tile__price product-tile__sale-price hidden">'
        '<span class="product-tile__price-savings">$9.00</span></span></div></div>'
    )


def test_fixture_tiles_give_name_price_link_and_one_url_per_photo() -> None:
    products = _scraper().parse_html(_soup(FIXTURE.read_text()), ["New"])
    first = products[0]
    assert first.item_name == "Daily Define Thin Strap Halter Tank Top Topaz"
    assert first.price == "$35.00"
    assert first.price_amount == Decimal("35.00")
    assert first.item_link == (
        "https://us.princesspolly.com/products/daily-define-thin-strap-halter-tank-top-topaz"
    )
    assert len(first.item_image_links) == len(set(first.item_image_links)) == 7


def test_placeholder_tiles_without_a_name_are_skipped() -> None:
    html = '<div class="product-tile"><div class="product-tile__name"> </div></div>'
    assert _scraper().parse_html(_soup(html), []) == []


def test_price_is_the_regular_price_not_the_hidden_sale_savings() -> None:
    products = _scraper().parse_html(_soup(_tile("Skirt A", "$52.00", "skirt-a")), [])
    assert [p.price for p in products] == ["$52.00"]


def test_discounted_tiles_give_the_struck_price_as_original_and_the_lower_as_current() -> None:
    products = _scraper().parse_html(_soup(SALE_FIXTURE.read_text()), [])
    assert [(p.price_amount, p.original_price_amount) for p in products[:3]] == [
        (Decimal("27.00"), Decimal("99.00")),
        (Decimal("62.00"), Decimal("89.00")),
        (Decimal("23.50"), Decimal("59.00")),
    ]
    assert "off" not in " ".join(p.price for p in products)


def test_full_price_tiles_on_the_same_page_give_no_original_price() -> None:
    products = _scraper().parse_html(_soup(SALE_FIXTURE.read_text()), [])
    assert [(p.price_amount, p.original_price_amount) for p in products[3:]] == [
        (Decimal("35.00"), None),
        (Decimal("69.00"), None),
    ]


def test_next_page_is_the_pagination_link_for_the_following_page() -> None:
    soup = _soup(FIXTURE.read_text())
    assert _scraper().next_page_url(soup, CATEGORY) == CATEGORY + "?page=2"
    assert _scraper().next_page_url(soup, CATEGORY + "?page=2") == CATEGORY + "?page=3"


def test_no_next_page_when_the_pagination_has_no_following_link() -> None:
    soup = _soup(FIXTURE.read_text())
    assert _scraper().next_page_url(soup, CATEGORY + "?page=3") is None
    assert _scraper().next_page_url(_soup("<html></html>"), CATEGORY) is None
