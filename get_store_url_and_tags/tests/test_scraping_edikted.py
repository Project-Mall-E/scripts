"""Tests for scraping.scrapers.edikted: prices, dropped cards, links, images and paging."""

from decimal import Decimal

import pytest
from bs4 import BeautifulSoup

from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store

TOPS = "https://edikted.com/collections/tops"


def _card(name: str, price: str, href: str | None) -> str:
    link = f'href="{href}"' if href else ""
    return f"""
    <product-card class="product-card">
      <div class="product-badges"><img src="//edikted.com/cdn/shop/files/badge.png"></div>
      <a class="product-card__image" {link}>
        <img src="//edikted.com/cdn/shop/files/{name.replace(" ", "-")}.jpg?width=600">
      </a>
      <div class="product-card__title">{name}</div>
      <div class="product-card__price">{price}</div>
    </product-card>"""


def _page(*cards: str, extra: str = "") -> BeautifulSoup:
    grid = f'<div class="collection__products-list">{"".join(cards)}</div>'
    return BeautifulSoup(grid + extra, "html.parser")


def _scraper():
    return get_scraper_for_store("Edikted")


def test_marked_down_card_has_the_current_and_the_original_price() -> None:
    price = (
        '<span class="price-highlight">$29.00</span>'
        '<s class="strike-through-price"><span>Comp. value</span> $58.00</s>'
    )
    [product] = _scraper().parse_html(_page(_card("Sale Top", price, "/products/a")), ["Tops"])

    assert product.price == "$58.00 $29.00"
    assert product.price_amount == Decimal("29.00")
    assert product.original_price_amount == Decimal("58.00")


def test_full_price_card_has_no_original_price() -> None:
    price = '<span class="price-highlight">$34.00</span>'
    [product] = _scraper().parse_html(_page(_card("New Top", price, "/products/b")), ["Tops"])

    assert product.price == "$34.00"
    assert product.price_amount == Decimal("34.00")
    assert product.original_price_amount is None


def test_link_drops_the_collection_and_images_skip_badges() -> None:
    card = _card("Lace Top", "$20.00", "/collections/tops/products/lace_top")
    [product] = _scraper().parse_html(_page(card), ["Tops"])

    assert product.item_link == "https://edikted.com/products/lace_top"
    assert product.item_image_links == ["https://edikted.com/cdn/shop/files/Lace-Top.jpg?width=600"]


def test_recommendations_outside_the_grid_are_not_read() -> None:
    soup = _page(
        _card("Grid Top", "$20.00", "/products/grid"),
        extra=f"<div class='ajax-cart__recs'>{_card('Cart Pick', '$9.00', '/products/c')}</div>",
    )
    assert [p.item_name for p in _scraper().parse_html(soup, [])] == ["Grid Top"]


def test_card_with_no_price_or_no_link_is_dropped() -> None:
    scraper = _scraper()
    soup = _page(
        _card("Whole Top", "$20.00", "/products/whole"),
        _card("No Price Top", "", "/products/no-price"),
        _card("No Link Top", "$21.00", None),
    )
    kept = scraper._drop_incomplete(scraper.parse_html(soup, []), TOPS)

    assert [p.item_name for p in kept] == ["Whole Top"]
    assert scraper.cards_dropped == 2


def _pagination(*pages: int) -> BeautifulSoup:
    items = "".join(
        f'<div class="pagination__list-item"><a href="/collections/tops?page={n}">{n}</a></div>'
        for n in pages
    )
    return BeautifulSoup(items, "html.parser")


@pytest.mark.parametrize(
    ("current_url", "links", "expected"),
    [
        (TOPS, (2, 3, 51), f"{TOPS}?page=2"),
        (f"{TOPS}?page=2", (1, 3, 51), f"{TOPS}?page=3"),
        (f"{TOPS}?page=51", (1, 49, 50), None),
    ],
)
def test_next_page_follows_the_numbered_links(current_url, links, expected) -> None:
    assert _scraper().next_page_url(_pagination(*links), current_url) == expected
