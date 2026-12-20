"""Tests for scraping.scrapers.hollister (offline)."""

from decimal import Decimal

from bs4 import BeautifulSoup

from get_store_url_and_tags.scraping.scrapers.hollister import HollisterScraper

CARD = """
<li data-testid="catalog-product-card" data-intlkic="{kic}">
  <a data-testid="product-card-link"
     href="/shop/us/p/{slug}?categoryId=166318&faceout=model&seq={seq}&gridProductPosition=4">
    <h2 data-testid="catalog-product-card-name">{name}</h2>
    {price}
  </a>
  {img}
</li>
"""
SALE = (
    '<span data-testid="product-price"><span class="screen-reader-text">Was $44.95, now $33.71'
    '</span><span data-testid="product-price-text-wrapper"><span>$44.95</span>'
    "<span>$33.71</span></span></span>"
)
PLAIN = (
    '<span data-testid="product-price"><span data-testid="product-price-text-wrapper">'
    "<span>$24.95</span></span></span>"
)
PLACEHOLDER = '<img data-testid="catalog-product-card-image" src="data:image/gif;base64,R0lGOD">'


def _card(**kw):
    values = {
        "kic": "KIC_1-2-3",
        "slug": "hoodie-1",
        "seq": "25",
        "name": "Hoodie",
        "price": PLAIN,
        "img": "",
    }
    return CARD.format(**{**values, **kw})


def _parse(*cards: str):
    soup = BeautifulSoup("<ul>" + "".join(cards) + "</ul>", "html.parser")
    return HollisterScraper().parse_html(soup, ["Tag"])


def test_reads_name_link_price_and_store() -> None:
    (p,) = _parse(_card())
    assert (p.store, p.item_name, p.price, p.price_amount) == (
        "Hollister",
        "Hoodie",
        "$24.95",
        Decimal("24.95"),
    )
    assert p.item_link == "https://www.hollisterco.com/shop/us/p/hoodie-1?seq=25"


def test_sale_price_gives_both_amounts_without_the_screen_reader_text() -> None:
    (p,) = _parse(_card(price=SALE))
    assert p.price == "$44.95 $33.71"
    assert (p.price_amount, p.original_price_amount) == (Decimal("33.71"), Decimal("44.95"))


def test_colours_of_one_style_keep_distinct_links() -> None:
    a, b = _parse(_card(seq="25", kic="KIC_A"), _card(seq="47", kic="KIC_B"))
    assert a.item_link != b.item_link
    assert a.item_link.endswith("?seq=25") and b.item_link.endswith("?seq=47")


def test_link_without_seq_has_no_query() -> None:
    card = _card().replace("seq=25", "x=1")
    (p,) = _parse(card)
    assert p.item_link == "https://www.hollisterco.com/shop/us/p/hoodie-1"


def test_placeholder_image_is_rebuilt_from_the_card_image_id() -> None:
    (p,) = _parse(_card(kic="KIC_9-8-7", img=PLACEHOLDER))
    assert p.item_image_links == [
        "https://img.hollisterco.com/is/image/anf/KIC_9-8-7_prod1?policy=product-medium"
    ]


def test_swatch_chips_are_not_product_images() -> None:
    swatch = (
        '<img src="https://img.hollisterco.com/is/image/anf/KIC_1_sw?policy=product-xsmall">'
        '<img src="https://img.hollisterco.com/is/image/anf/KIC_1_model1?policy=product-medium">'
    )
    (p,) = _parse(_card(img=swatch))
    assert p.item_image_links == [
        "https://img.hollisterco.com/is/image/anf/KIC_1_model1?policy=product-medium"
    ]


def test_card_without_name_is_skipped() -> None:
    assert _parse(_card(name="")) == []


def test_card_with_missing_price_has_no_price_amount() -> None:
    (p,) = _parse(_card(price=""))
    assert p.price is None and p.price_amount is None
