"""Tests for scraping.images: lazy-load attributes, placeholders, size variants."""

from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from get_store_url_and_tags.scraping.images import asset_id, collect_image_urls, is_placeholder
from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store

BASE = "https://www.shop.example"
FIXTURES = Path(__file__).parent / "fixtures"
GIF_1X1 = "data:image/gif;base64,R0lGODlhAQABAIAAAP///wAAACH5BAEAAAAALAAAAAABAAEAAAICRAEAOw"
S7 = "https://s7d2.scene7.com/is/image/aeo"


def _card(html: str):
    return BeautifulSoup(f"<div>{html}</div>", "html.parser").div


def test_collect_image_urls_makes_urls_absolute() -> None:
    card = _card(
        '<img src="//cdn.example/a.jpg"><img src="/b.jpg"><img src="https://x.example/c.jpg">'
    )
    assert collect_image_urls(card, BASE) == [
        "https://cdn.example/a.jpg",
        "https://www.shop.example/b.jpg",
        "https://x.example/c.jpg",
    ]


def test_collect_image_urls_drops_data_and_empty_and_dedupes() -> None:
    card = _card(
        '<img src="data:image/gif;base64,AAAA"><img src=""><img>'
        '<img src="/a.jpg"><img src="/a.jpg"><img src="/b.jpg">'
    )
    assert collect_image_urls(card, BASE) == [BASE + "/a.jpg", BASE + "/b.jpg"]


def test_collect_image_urls_reads_srcset_and_data_src_in_dom_order() -> None:
    card = _card(
        '<img src="/s.jpg" data-src="/d.jpg" srcset="/one.jpg 1x, //cdn.example/two.jpg 2x">'
    )
    assert collect_image_urls(card, BASE) == [
        BASE + "/s.jpg",
        BASE + "/d.jpg",
        BASE + "/one.jpg",
        "https://cdn.example/two.jpg",
    ]


def test_collect_image_urls_attrs_limit_and_keep_filter() -> None:
    card = _card('<img src="/a_sw.jpg" data-src="/lazy.jpg"><img src="/b.jpg">')
    assert collect_image_urls(card, BASE, attrs=("src",), keep=lambda u: "_sw" not in u) == [
        BASE + "/b.jpg"
    ]


def test_reads_data_src_when_src_is_a_placeholder() -> None:
    card = _card(f'<img src="{GIF_1X1}" data-src="/real.jpg">')
    assert collect_image_urls(card, BASE) == [BASE + "/real.jpg"]


def test_reads_picture_source_srcset() -> None:
    card = _card(
        '<picture><source srcset="/from-source.webp 1x"><img src="/fallback.jpg"></picture>'
    )
    assert collect_image_urls(card, BASE) == [BASE + "/from-source.webp", BASE + "/fallback.jpg"]


def test_reads_data_srcset_on_a_source() -> None:
    card = _card('<picture><source data-srcset="/lazy.jpg 1x"><img src=""></picture>')
    assert collect_image_urls(card, BASE) == [BASE + "/lazy.jpg"]


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "  ",
        GIF_1X1,
        "data:,",
        "#",
        "https://cdn.example/img/1x1.gif",
        "https://cdn.example/spacer.gif",
        "https://cdn.example/a/blank.png?v=2",
    ],
)
def test_is_placeholder_true(value) -> None:
    assert is_placeholder(value) is True


@pytest.mark.parametrize(
    "value", ["https://cdn.example/a.jpg", "/img/pixel-shirt.jpg", "/p/11x11.jpg"]
)
def test_is_placeholder_false(value) -> None:
    assert is_placeholder(value) is False


def test_placeholder_urls_are_dropped_from_a_card() -> None:
    card = _card(f'<img src="{GIF_1X1}"><img src="/img/1x1.gif"><img src="/ok.jpg">')
    assert collect_image_urls(card, BASE) == [BASE + "/ok.jpg"]


def test_scene7_asset_id_ignores_query_and_size() -> None:
    assert asset_id(f"{S7}/abc_1?wid=200") == asset_id(f"{S7}/abc_1?$plp-web-desktop$&fmt=jpeg")
    assert asset_id(f"{S7}/abc_1") != asset_id(f"{S7}/abc_2")
    assert asset_id("https://a.example/is/image/aeo/x") != asset_id(
        "https://a.example/is/image/other/x"
    )


def test_size_variants_of_one_photo_count_once_and_the_largest_wins() -> None:
    card = _card(f'<img srcset="{S7}/a?wid=200 200w, {S7}/a?wid=800 800w, {S7}/a?wid=400 400w">')
    assert collect_image_urls(card, BASE) == [f"{S7}/a?wid=800"]


def test_largest_wins_across_tags_and_keeps_first_position() -> None:
    card = _card(
        f'<img src="{S7}/a?wid=100"><img src="{S7}/b?wid=100">'
        f'<picture><source srcset="{S7}/a?wid=900"></picture>'
    )
    assert collect_image_urls(card, BASE) == [f"{S7}/a?wid=900", f"{S7}/b?wid=100"]


def test_policy_names_rank_by_size() -> None:
    base = "https://img.example/is/image/anf/KIC_1_prod1"
    card = _card(f'<img src="{base}?policy=product-small"><img src="{base}?policy=product-large">')
    assert collect_image_urls(card, BASE) == [f"{base}?policy=product-large"]


def test_x_descriptors_rank_by_density() -> None:
    card = _card('<img srcset="/a.jpg?lo 1x, /a.jpg?hd 2x">')
    assert collect_image_urls(card, BASE) == [BASE + "/a.jpg?hd"]


def test_img_beats_source_on_a_tie() -> None:
    card = _card(f'<picture><source srcset="{S7}/a?fmt=webp"><img src="{S7}/a?fmt=jpeg"></picture>')
    assert collect_image_urls(card, BASE) == [f"{S7}/a?fmt=jpeg"]


@pytest.mark.parametrize("store", ["AmericanEagle", "Abercrombie"])
def test_scrapers_read_every_lazy_attribute_form(store: str) -> None:
    scraper = get_scraper_for_store(store)
    card = _card(
        f'<img src="{GIF_1X1}" data-src="{S7}/one?wid=300">'
        f'<picture><source srcset="{S7}/two?wid=500 500w, {S7}/two?wid=900 900w">'
        f'<img src="{GIF_1X1}"></picture>'
    )
    assert scraper.extract_images(card) == [f"{S7}/one?wid=300", f"{S7}/two?wid=900"]


@pytest.mark.parametrize(
    ("store", "file_name", "per_product"),
    [("AmericanEagle", "tops-cat10025.html", 2), ("Abercrombie", "handmade-listing.html", 1)],
)
def test_saved_listing_html_gives_one_real_image_per_photo(
    store: str, file_name: str, per_product: int
) -> None:
    slug = store.lower()
    html = (FIXTURES / slug / file_name).read_text(encoding="utf-8")
    products = get_scraper_for_store(store).parse_html(BeautifulSoup(html, "html.parser"), [])
    assert products
    for product in products:
        links = product.item_image_links
        assert len(links) == per_product
        assert len({asset_id(u) for u in links}) == len(links)
        assert not any(is_placeholder(u) for u in links)
