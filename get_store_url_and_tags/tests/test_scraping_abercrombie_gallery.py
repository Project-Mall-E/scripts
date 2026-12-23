"""Abercrombie product page gallery: parser on saved pages (real pages, trimmed to the
JSON-LD and the image section) and the product page stage with the hook."""

from pathlib import Path

from bs4 import BeautifulSoup

from get_store_url_and_tags.scraping.pdp import PdpEnricher
from get_store_url_and_tags.scraping.scrapers.abercrombie import (
    AbercrombieScraper,
    gallery_from_page,
)

from .test_scraping_pdp import FakePage, fast_guard, make_product

FIXTURES = Path(__file__).parent / "fixtures" / "abercrombie"
BASE = "https://img.abercrombie.com/is/image/anf/"
GRID_ID = "KIC_120-6263-00779-478"
VIEWS = ["model1", "model2", "model3", "model4", "model5", "prod1", "prod2"]
LINK = "https://www.abercrombie.com/shop/us/p/a-and-f-essential-crew-sweater-63845823"


def soup(name):
    return BeautifulSoup((FIXTURES / name).read_text(), "html.parser")


def test_gallery_takes_every_image_in_page_order_at_large_size():
    images = gallery_from_page(soup("product-page-gallery.html"))
    assert [i["view"] for i in images] == VIEWS
    assert [i["url"] for i in images] == [
        f"{BASE}{GRID_ID}_{v}?policy=product-large" for v in VIEWS
    ]
    assert [i["position"] for i in images] == list(range(1, 8))


def test_gallery_ignores_swatches_and_outfit_cards_outside_the_image_section():
    urls = " ".join(i["url"] for i in gallery_from_page(soup("product-page-gallery.html")))
    assert "_sw" not in urls
    assert urls.count("KIC_") == 7  # only this product's seven photos


def test_gallery_of_a_product_with_one_photo_is_that_photo():
    images = gallery_from_page(soup("product-page-single-image.html"))
    assert [i["view"] for i in images] == ["prod1"]
    assert images[0]["url"].endswith("_prod1?policy=product-large")


def test_gallery_dedupes_one_image_shown_at_two_sizes():
    html = (
        '<section data-testid="product-image-section">'
        f'<img src="{BASE}KIC_1-2-3_model1?policy=product-medium">'
        f'<img src="{BASE}KIC_1-2-3_model1?policy=product-extra-large">'
        f'<img src="{BASE}KIC_1-2-3_life1">'
        "</section>"
    )
    images = gallery_from_page(BeautifulSoup(html, "html.parser"))
    assert [i["view"] for i in images] == ["model1", "life1"]


def test_gallery_is_empty_without_an_image_section():
    assert gallery_from_page(BeautifulSoup("<body><img src='x.jpg'></body>", "html.parser")) == []


def test_scraper_exposes_the_hook():
    assert len(AbercrombieScraper().gallery_images(soup("product-page-gallery.html"))) == 7


async def test_product_page_stage_saves_the_whole_gallery_to_product_images():
    html = (FIXTURES / "product-page-gallery.html").read_text()
    product = make_product(LINK)
    enricher = PdpEnricher(
        "Abercrombie",
        fast_guard(),
        page_wait_seconds=0,
        gallery=AbercrombieScraper().gallery_images,
    )
    stats = await enricher.enrich(FakePage({LINK: html}), [product])
    assert stats.fetched == 1
    assert [i["view"] for i in product.product_images] == VIEWS
    assert len(product.item_image_links) == 7
    assert all(u.endswith("?policy=product-large") for u in product.item_image_links)


async def test_without_a_gallery_hook_the_json_ld_image_is_kept():
    html = (FIXTURES / "product-page-gallery.html").read_text()
    product = make_product(LINK)
    await PdpEnricher("Abercrombie", fast_guard(), page_wait_seconds=0).enrich(
        FakePage({LINK: html}), [product]
    )
    assert [i["view"] for i in product.product_images] == [None]  # JSON-LD lists one image


async def test_bot_check_page_stops_the_store_and_saves_no_images():
    links = [f"https://www.abercrombie.com/shop/us/p/p-{i}" for i in range(3)]
    html = "<html><head><title>Client Challenge</title></head><body></body></html>"
    products = [make_product(link) for link in links]
    guard = fast_guard(backoff_seconds=(0.0,))
    enricher = PdpEnricher("Abercrombie", guard, page_wait_seconds=0, gallery=gallery_from_page)
    stats = await enricher.enrich(FakePage({link: html for link in links}), products)
    assert guard.is_stopped("Abercrombie")
    assert stats.fetched == 0
    assert all(not p.product_images for p in products)
