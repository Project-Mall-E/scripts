"""Tests for scraping.scrapers.abercrombie."""

from decimal import Decimal

import pytest
from bs4 import BeautifulSoup

from get_store_url_and_tags.scraping.orchestrator import merge_duplicate_products
from get_store_url_and_tags.scraping.parsing import class_contains
from get_store_url_and_tags.scraping.scrapers.abercrombie import (
    AbercrombieScraper,
    _is_usable_abercrombie_cdn_image,
    _product_name_only,
)


def test_is_usable_abercrombie_cdn_image_non_cdn_always_ok() -> None:
    assert _is_usable_abercrombie_cdn_image("https://www.abercrombie.com/img/x.jpg") is True


def test_is_usable_abercrombie_cdn_image_rejects_xsmall_policy() -> None:
    assert (
        _is_usable_abercrombie_cdn_image(
            "https://img.abercrombie.com/is/image/anf/KIC_1_prod1?policy=product-xsmall"
        )
        is False
    )


def test_is_usable_abercrombie_cdn_image_rejects_sw_swatch_even_with_medium() -> None:
    u = "https://img.abercrombie.com/is/image/anf/KIC_116-6064-00186-221_sw?policy=product-medium"
    assert _is_usable_abercrombie_cdn_image(u) is False


def test_is_usable_abercrombie_cdn_image_accepts_prod_medium() -> None:
    u = "https://img.abercrombie.com/is/image/anf/KIC_116-6063-00185-401_prod1?policy=product-medium"
    assert _is_usable_abercrombie_cdn_image(u) is True


def test_abercrombie_parse_html_skips_xsmall_and_swatch_cdn_urls() -> None:
    html = """
    <li data-testid="catalog-product-card">
      <span data-testid="catalog-product-card-name">Shorts</span>
      <span data-testid="product-price">$65</span>
      <a href="/p/1">L</a>
      <img src="https://img.abercrombie.com/is/image/anf/KIC_116-6063-00185-401_prod1?policy=product-medium" />
      <img src="https://img.abercrombie.com/is/image/anf/KIC_116-6064-00186-221_sw?policy=product-xsmall" />
      <img src="https://img.abercrombie.com/is/image/anf/KIC_116-6063-00185-401_sw?policy=product-xsmall" />
    </li>
    """
    soup = BeautifulSoup(html, "html.parser")
    products = AbercrombieScraper().parse_html(soup, [])
    assert len(products) == 1
    assert products[0].item_image_links == [
        "https://img.abercrombie.com/is/image/anf/KIC_116-6063-00185-401_prod1?policy=product-medium",
    ]


def testclass_contains_list() -> None:
    assert class_contains(["productCard-module__productCard"], "productCard") is True
    assert class_contains(["other"], "productCard") is False
    assert class_contains([], "x") is False


def testclass_contains_str() -> None:
    assert class_contains("link-button", "link") is True
    assert class_contains("link-button", "link", case_sensitive=False) is True


def testclass_contains_case_insensitive() -> None:
    assert class_contains("LINK", "link", case_sensitive=False) is True


def test_product_name_only_empty() -> None:
    assert _product_name_only("") == ""
    assert _product_name_only(None) == ""


def test_product_name_only_activating_element() -> None:
    assert _product_name_only("Activating this element") == ""


def test_product_name_only_strips_price() -> None:
    assert _product_name_only("Cool Shirt $14.95") == "Cool Shirt"
    assert _product_name_only("Item Price After 25% Off") == "Item"


def test_product_name_only_first_line() -> None:
    assert _product_name_only("Line1\nLine2") == "Line1"


def test_abercrombie_content_ready_selector() -> None:
    s = AbercrombieScraper()
    sel = s.content_ready_selector()
    assert sel is not None
    assert "catalog-product-card" in sel


def test_abercrombie_parse_html_data_testid() -> None:
    html = """
    <div>
      <li data-testid="catalog-product-card">
        <span data-testid="catalog-product-card-name">Shirt Name</span>
        <span data-testid="catalog-product-card-color">Heather Gray</span>
        <span data-testid="product-price">$29.00</span>
        <a href="/p/shirt-1">Link</a>
        <img src="/img/shirt.jpg" />
      </li>
    </div>
    """
    soup = BeautifulSoup(html, "html.parser")
    scraper = AbercrombieScraper()
    products = scraper.parse_html(soup, ["Womens", "Tops"])
    assert len(products) == 1
    assert products[0].item_name == "Shirt Name"
    assert products[0].item_descriptions == ["heather", "gray"]
    assert products[0].price == "$29.00"
    assert products[0].item_link == "https://www.abercrombie.com/p/shirt-1"
    assert products[0].tags == ["Womens", "Tops"]


def test_abercrombie_parse_html_fallback_class() -> None:
    html = """
    <li class="productCard-module__productCard">
      <h2>Fallback Shirt</h2>
      <span class="price-value">$19</span>
      <a href="/p/2">L</a>
      <img src="/i/2.jpg" />
    </li>
    """
    soup = BeautifulSoup(html, "html.parser")
    scraper = AbercrombieScraper()
    products = scraper.parse_html(soup, [])
    assert len(products) == 1
    assert "Fallback" in products[0].item_name
    assert products[0].price == "$19"


def test_abercrombie_parse_html_relative_link() -> None:
    html = """
    <li data-testid="catalog-product-card">
      <span data-testid="catalog-product-card-name">X</span>
      <span data-testid="product-price">$1</span>
      <a href="/p/rel">L</a>
      <img src="/i/1.jpg" />
    </li>
    """
    soup = BeautifulSoup(html, "html.parser")
    scraper = AbercrombieScraper()
    products = scraper.parse_html(soup, [])
    assert products[0].item_link == "https://www.abercrombie.com/p/rel"


def test_abercrombie_parse_html_duplicate_dollar_cleanup() -> None:
    html = """
    <li data-testid="catalog-product-card">
      <span data-testid="catalog-product-card-name">Y</span>
      <span data-testid="product-price">$25$25</span>
      <a href="/p/3">L</a>
      <img src="/i/3.jpg" />
    </li>
    """
    soup = BeautifulSoup(html, "html.parser")
    scraper = AbercrombieScraper()
    products = scraper.parse_html(soup, [])
    assert products[0].price == "$25"


def test_abercrombie_parse_html_rejects_1x1_gif_data_uri_image() -> None:
    html = """
    <div>
      <li data-testid="catalog-product-card">
        <span data-testid="catalog-product-card-name">Shirt Name</span>
        <span data-testid="product-price">$29.00</span>
        <a href="/p/shirt-1">Link</a>
        <img src="data:image/gif;base64,R0lGODlhAQABAIAAAP///wAAACH5BAEAAAAALAAAAAABAAEAAAICRAEAOw" />
      </li>
    </div>
    """
    soup = BeautifulSoup(html, "html.parser")
    scraper = AbercrombieScraper()
    products = scraper.parse_html(soup, ["Womens", "Tops"])
    assert len(products) == 1
    assert products[0].item_image_links == []


def test_abercrombie_parse_html_resolves_relative_image() -> None:
    html = """
    <div>
      <li data-testid="catalog-product-card">
        <span data-testid="catalog-product-card-name">Shirt Name</span>
        <span data-testid="product-price">$29.00</span>
        <a href="/p/shirt-1">Link</a>
        <img src="/img/shirt.jpg" />
      </li>
    </div>
    """
    soup = BeautifulSoup(html, "html.parser")
    scraper = AbercrombieScraper()
    products = scraper.parse_html(soup, [])
    assert len(products) == 1
    assert products[0].item_image_links == [
        "https://www.abercrombie.com/img/shirt.jpg",
    ]


def test_abercrombie_parse_html_drills_down_to_valid_image_when_first_is_placeholder() -> None:
    html = """
    <div>
      <li data-testid="catalog-product-card">
        <span data-testid="catalog-product-card-name">Shirt Name</span>
        <span data-testid="product-price">$29.00</span>
        <a href="/p/shirt-1">Link</a>
        <img src="data:image/gif;base64,R0lGODlhAQABAIAAAP///wAAACH5BAEAAAAALAAAAAABAAEAAAICRAEAOw" />
        <img src="/img/shirt-real.jpg" />
      </li>
    </div>
    """
    soup = BeautifulSoup(html, "html.parser")
    scraper = AbercrombieScraper()
    products = scraper.parse_html(soup, ["Womens", "Tops"])
    assert len(products) == 1
    assert products[0].item_image_links == [
        "https://www.abercrombie.com/img/shirt-real.jpg",
    ]


def test_abercrombie_parse_html_uses_intlkic_when_only_placeholder_src() -> None:
    html = """
    <div>
      <li data-testid="catalog-product-card" data-intlkic="KIC_116-6033-00102-900">
        <span data-testid="catalog-product-card-name">Shirt Name</span>
        <span data-testid="product-price">$29.00</span>
        <a href="/p/shirt-1">Link</a>
        <img src="data:image/gif;base64,R0lGODlhAQABAIAAAP///wAAACH5BAEAAAAALAAAAAABAAEAAAICRAEAOw" />
      </li>
    </div>
    """
    soup = BeautifulSoup(html, "html.parser")
    scraper = AbercrombieScraper()
    products = scraper.parse_html(soup, ["Womens", "Tops"])
    assert len(products) == 1
    assert products[0].item_image_links == [
        "https://img.abercrombie.com/is/image/anf/KIC_116-6033-00102-900_prod1?policy=product-medium",
    ]


def test_abercrombie_parse_html_collects_multiple_distinct_images() -> None:
    html = """
    <div>
      <li data-testid="catalog-product-card">
        <span data-testid="catalog-product-card-name">Shirt Name</span>
        <span data-testid="product-price">$29.00</span>
        <a href="/p/shirt-1">Link</a>
        <img src="/img/a.jpg" />
        <img src="/img/b.jpg" />
      </li>
    </div>
    """
    soup = BeautifulSoup(html, "html.parser")
    scraper = AbercrombieScraper()
    products = scraper.parse_html(soup, [])
    assert len(products) == 1
    assert products[0].item_image_links == [
        "https://www.abercrombie.com/img/a.jpg",
        "https://www.abercrombie.com/img/b.jpg",
    ]


def test_abercrombie_parse_html_dedupes_duplicate_image_urls() -> None:
    html = """
    <div>
      <li data-testid="catalog-product-card">
        <span data-testid="catalog-product-card-name">Shirt Name</span>
        <span data-testid="product-price">$29.00</span>
        <a href="/p/shirt-1">Link</a>
        <img src="/img/same.jpg" />
        <img src="/img/same.jpg" />
      </li>
    </div>
    """
    soup = BeautifulSoup(html, "html.parser")
    scraper = AbercrombieScraper()
    products = scraper.parse_html(soup, [])
    assert products[0].item_image_links == ["https://www.abercrombie.com/img/same.jpg"]


def test_abercrombie_parse_html_sale_price_fills_numeric_fields() -> None:
    html = """
    <li data-testid="catalog-product-card">
      <span data-testid="catalog-product-card-name">Z</span>
      <span data-testid="product-price">$49.95$29.95</span>
      <a href="/p/4">L</a>
      <img src="/i/4.jpg" />
    </li>
    """
    products = AbercrombieScraper().parse_html(BeautifulSoup(html, "html.parser"), [])
    assert products[0].price == "$49.95$29.95"
    assert products[0].price_amount == Decimal("29.95")
    assert products[0].original_price_amount == Decimal("49.95")
    assert products[0].currency == "USD"


@pytest.mark.parametrize(
    ("sentence", "visible", "price", "amount", "original"),
    [
        ("Was $100, now $70", ["$100", "$70"], "$100 $70", "70", "100"),
        ("$25", ["$25"], "$25", "25", None),
        ("$35", ["$35", "$35"], "$35", "35", None),
    ],
)
def test_abercrombie_saves_only_the_visible_prices(
    sentence, visible, price, amount, original
) -> None:
    spans = "".join(f'<span class="product-price-text">{v}</span>' for v in visible)
    html = f"""
    <ul><li data-testid="catalog-product-card">
      <h2 data-testid="catalog-product-card-name">Tee</h2>
      <span data-testid="product-price"><span class="screen-reader-text">{sentence}</span>
      <span data-testid="product-price-text-wrapper">{spans}<span class="clearance-badge">Price When You Buy 4+ Items</span></span></span>
      <a class="link" href="/p/tee">Tee</a>
    </li></ul>
    """
    (product,) = AbercrombieScraper().parse_html(BeautifulSoup(html, "html.parser"), [])
    assert product.price == price
    assert product.price_amount == Decimal(amount)
    assert product.original_price_amount == (Decimal(original) if original else None)


def test_abercrombie_sale_text_without_the_price_wrapper_is_cleaned() -> None:
    html = """
    <ul><li data-testid="catalog-product-card">
      <h2 data-testid="catalog-product-card-name">Jean</h2>
      <span data-testid="product-price">Was $90, now $63$90$63</span>
      <a class="link" href="/p/jean">Jean</a>
    </li></ul>
    """
    (product,) = AbercrombieScraper().parse_html(BeautifulSoup(html, "html.parser"), [])
    assert product.price == "$90 $63"
    assert (product.price_amount, product.original_price_amount) == (Decimal("63"), Decimal("90"))


def _colour_card(query: str) -> str:
    return f"""
    <li data-testid="catalog-product-card">
      <h2 data-testid="catalog-product-card-name">Hoodie</h2>
      <span data-testid="product-price">$49</span>
      <a class="link" href="/shop/us/p/hoodie-1{query}">Hoodie</a>
    </li>
    """


def _parse_category(query: str, category: str, tags: list[str]):
    soup = BeautifulSoup("<ul>" + _colour_card(query) + "</ul>", "html.parser")
    (product,) = AbercrombieScraper().parse_html(soup, tags)
    product.categories = [{"url": category, "tags": list(tags)}]
    return product


HOODIE = "https://www.abercrombie.com/shop/us/p/hoodie-1"
WOMENS_QUERY = (
    "?categoryId=12204&faceout=model&seq=02&gridProductPosition=4&afsource=social&pagefm=a"
)
SALE_QUERY = "?categoryId=99999&faceout=prod&seq=02&gridProductPosition=61&afsource=email"


@pytest.mark.parametrize("query", [WOMENS_QUERY, SALE_QUERY, "?seq=02"])
def test_abercrombie_link_keeps_only_the_colour(query) -> None:
    assert _parse_category(query, "c", []).item_link == f"{HOODIE}?seq=02"


def test_abercrombie_colours_of_one_style_stay_two_products() -> None:
    found = [
        _parse_category("?categoryId=1&seq=02", "c", ["a"]),
        _parse_category("?categoryId=1&seq=07", "c", ["a"]),
    ]
    merged, duplicates = merge_duplicate_products(found)
    assert [p.item_link for p in merged] == [f"{HOODIE}?seq=02", f"{HOODIE}?seq=07"]
    assert duplicates == 0


@pytest.mark.parametrize("query", ["", "?categoryId=12204&gridProductPosition=4"])
def test_abercrombie_link_without_seq_has_no_query(query) -> None:
    assert _parse_category(query, "c", []).item_link == HOODIE


def test_same_colour_on_two_category_pages_merges_into_one_product() -> None:
    found = [
        _parse_category(WOMENS_QUERY, "https://a.test/womens", ["Womens", "Hoodies"]),
        _parse_category(SALE_QUERY, "https://a.test/sale", ["Sale"]),
    ]
    merged, duplicates = merge_duplicate_products(found)
    (product,) = merged
    assert duplicates == 1
    assert product.item_link == f"{HOODIE}?seq=02"
    assert product.tags == ["Womens", "Hoodies", "Sale"]
    assert product.categories == [
        {"url": "https://a.test/womens", "tags": ["Womens", "Hoodies"]},
        {"url": "https://a.test/sale", "tags": ["Sale"]},
    ]
