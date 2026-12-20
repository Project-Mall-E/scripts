"""Brandy Melville: card parsing of a collection page, and the load-more paging hook."""

import asyncio
from decimal import Decimal
from pathlib import Path

from bs4 import BeautifulSoup

from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store

FIXTURE = Path(__file__).parent / "fixtures" / "brandymelville" / "collections-just-in.html"


def _card(i: int, price_html: str, href: str | None = "p") -> str:
    link_open = f'<a class="full-unstyled-link" href="/products/{href}{i}">' if href else "<a>"
    return (
        f'<li class="grid__item">{link_open}<div class="card">'
        f'<img src="//cdn.test/{i}_533x.jpg" srcset="//cdn.test/{i}_165x.jpg 165w, '
        f'//cdn.test/{i}_360x.jpg 360w"></div>'
        f'<div class="card-information__text">Item {i}</div>{price_html}</a></li>'
    )


def _parse(html: str):
    scraper = get_scraper_for_store("BrandyMelville")
    return scraper.parse_html(BeautifulSoup(html, "html.parser"), ["Tops"])


def test_reads_every_card_of_the_saved_page_with_all_fields() -> None:
    products = _parse(FIXTURE.read_text(encoding="utf-8"))
    assert len(products) == 20
    assert len({p.item_link for p in products}) == 20
    for p in products:
        assert p.item_name and p.item_link and p.price_amount and p.item_image_links
        assert p.currency == "USD"
    known = next(p for p in products if p.item_link.endswith("/products/avery-top-2"))
    assert (known.item_name, known.price, known.price_amount) == ("Avery Top", "$24", Decimal(24))


def test_each_card_keeps_one_image_the_largest_not_the_srcset_copies() -> None:
    price = '<span class="price-item price-item--regular">$30</span>'
    products = _parse(f"<ul>{_card(1, price)}{_card(2, price)}</ul>")
    assert [p.item_image_links for p in products] == [
        ["https://cdn.test/1_533x.jpg"],
        ["https://cdn.test/2_533x.jpg"],
    ]


def test_sale_price_wins_over_the_regular_price() -> None:
    price = (
        '<span class="price-item price-item--regular">$50</span>'
        '<span class="price-item price-item--sale">$35</span>'
    )
    (product,) = _parse(f"<ul>{_card(1, price)}</ul>")
    assert product.price == "$35"


def test_card_without_a_price_or_link_is_dropped_by_the_completeness_rule() -> None:
    scraper = get_scraper_for_store("BrandyMelville")
    cheap = '<span class="price-item--regular">$9</span>'
    html = "<ul>" + _card(1, "") + _card(2, cheap, None) + "</ul>"
    soup = BeautifulSoup(html, "html.parser")
    parsed = scraper.parse_html(soup, [])
    kept = scraper._drop_incomplete(parsed, "https://us.brandymelville.com/collections/x")
    assert kept == []


class _FakePage:
    def __init__(self, has_marker: bool) -> None:
        self.has_marker = has_marker
        self.scripts: list[str] = []

    async def evaluate(self, script: str) -> bool:
        self.scripts.append(script)
        return self.has_marker


def test_load_more_scrolls_the_marker_into_view_and_reports_whether_it_exists() -> None:
    scraper = get_scraper_for_store("BrandyMelville")
    page = _FakePage(True)
    assert asyncio.run(scraper.load_more(page, scroll_delay_seconds=0)) is True
    assert ".load-more" in page.scripts[0] and "scrollIntoView" in page.scripts[0]
    assert asyncio.run(scraper.load_more(_FakePage(False), scroll_delay_seconds=0)) is False
