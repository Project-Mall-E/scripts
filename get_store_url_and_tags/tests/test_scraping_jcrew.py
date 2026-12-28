"""Tests for scraping.scrapers.jcrew: names, prices, links, images, paging, tags, store entry."""

import asyncio
import json
from decimal import Decimal
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from get_store_url_and_tags.scraping.card_scraper import CardScraper
from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.tagging import TagExtractor, TagNormalizer

STORES = Path(__file__).parent.parent / "config" / "stores.json"
CATEGORY = "https://www.jcrew.com/plp/womens/categories/clothing/sweaters"
PRODUCT = "https://www.jcrew.com/m/womens/categories/clothing/sweaters"


def _price(kind: str, text: str) -> str:
    return f'<span data-testid="{kind}">{text}</span>'


def _card(code: str, name: str, prices: str, style: str = "MQ315", color: str = "BL1") -> str:
    href = (
        f"/m/womens/categories/clothing/sweaters/{style}"
        f"?display=standard&amp;fit=Classic&amp;colorProductCode={code}&amp;colorCode={color}"
    )
    return f"""
    <li class="tile" data-cnstrc-item-id="{code}" data-cnstrc-item-name="{name}">
      <a href="{href}">
        <img src="https://www.jcrew.com/s7-img-facade/{code}_{color}_m?wid=960&amp;hei=960">
      </a>
      <img src="https://www.jcrew.com/s7-img-facade/{code}_{color}_sw?$pdp_sw20$">
      <div data-testid="productPrice">{prices}</div>
    </li>"""


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def _parse(html: str):
    return get_scraper_for_store("JCrew").parse_html(_soup(html), ["Womens", "Sweaters"])


def test_marked_down_card_has_the_current_and_the_original_price() -> None:
    prices = _price("wasPrice", "Original Price: $198") + _price("nowPrice", "Sale Price: $108.99")

    [product] = _parse(_card("CY318", "Shirt jacket", prices + "<span>(45% Off)</span>"))

    assert product.price_amount == Decimal("108.99")
    assert product.original_price_amount == Decimal("198")


def test_card_with_one_price_has_no_original_price() -> None:
    [product] = _parse(_card("DA174", "Fair Isle sweater", _price("currentPrice", "$188")))

    assert product.price == "$188"
    assert product.price_amount == Decimal("188")
    assert product.original_price_amount is None


def test_a_range_saves_its_lowest_price_for_both_prices() -> None:
    sale = "Sale Price: from $107.99 <span>-</span> to $112.99"
    prices = _price("wasPrice", "$198-$248") + _price("selectColorPrice", sale)

    [product] = _parse(_card("CZ1", "Cashmere sweater", prices))

    assert product.price_amount == Decimal("107.99")
    assert product.original_price_amount == Decimal("198")


def test_a_full_price_range_has_no_original_price() -> None:
    [product] = _parse(_card("CR341", "Hoodie", _price("wasPrice", "$198-$228")))

    assert product.price_amount == Decimal("198")
    assert product.original_price_amount is None


def test_name_link_and_image() -> None:
    [product] = _parse(_card("CX627", "Tiny Rollneck&amp;trade;", _price("currentPrice", "$98")))

    assert product.item_name == "Tiny Rollneck™"
    assert product.item_link == f"{PRODUCT}/MQ315?colorProductCode=CX627"
    assert product.item_image_links == [
        "https://www.jcrew.com/s7-img-facade/CX627_BL1_m?wid=960&hei=960"
    ]


def test_codes_of_one_style_stay_apart_and_shades_of_one_code_do_not() -> None:
    price = _price("currentPrice", "$98")
    cards = (
        _card("CX627", "Rollneck", price, color="BL1")
        + _card("CX627", "Rollneck", price, color="RD2")
        + _card("CZ999", "Rollneck", price)
    )

    products = _parse(cards)

    assert [p.item_link for p in products] == [
        f"{PRODUCT}/MQ315?colorProductCode=CX627",
        f"{PRODUCT}/MQ315?colorProductCode=CZ999",
    ]
    scraper = get_scraper_for_store("JCrew")
    assert {scraper.style_group_id(p) for p in products} == {"JCrew:MQ315"}


@pytest.mark.parametrize(
    ("slug", "name"),
    [
        ("petite-soleil-pant", "Petite Soleil pant"),
        ("us-ski-amp-snowboard-by-jcrew-jacket", "U.S. Ski &amp;amp; Snowboard by J.Crew jacket"),
        ("83-rollnecktrade-sweater", "'83 Rollneck&amp;trade; sweater"),
    ],
)
def test_a_name_in_the_path_is_left_out_of_the_link(slug: str, name: str) -> None:
    card = _card("CX1", name, _price("currentPrice", "$98"), style=f"{slug}/ME988")

    [product] = _parse(card)

    assert product.item_link == f"{PRODUCT}/ME988?colorProductCode=CX1"


def _listing(page: int, last: int, codes: list[str]) -> str:
    """A category page with its page buttons, and the button that changes the page size."""
    buttons = "".join(
        f'<button to="/plp/womens/categories/clothing/sweaters?Npge={n}">{n}</button>'
        for n in range(1, last + 1)
    )
    buttons += (
        f'<button to="/plp/womens/categories/clothing/sweaters?Npge={page + 1}&amp;Nrpp=120">'
    )
    cards = "".join(_card(c, c, _price("currentPrice", "$98")) for c in codes)
    return f'{cards}<nav aria-label="Product Pagination">{buttons}</button></nav>'


def test_paging_loads_the_next_products_and_stops_at_the_end() -> None:
    pages = {
        CATEGORY: _listing(1, 2, ["A1", "A2"]),
        f"{CATEGORY}?Npge=2": _listing(2, 2, ["A2", "B1"]),
    }
    visited: list[str] = []

    class Page:
        class mouse:
            @staticmethod
            async def wheel(x, y):
                pass

        async def goto(self, url, **kwargs):
            visited.append(url)

        async def wait_for_selector(self, selector, **kwargs):
            pass

        async def content(self):
            return pages[visited[-1]]

    products = asyncio.run(
        get_scraper_for_store("JCrew").scrape(
            Page(),
            CATEGORY,
            ["Womens", "Sweaters"],
            page_wait_seconds=0,
            scroll_delay_seconds=0,
            max_pages=5,
            suspect_block_bytes=0,
        )
    )

    assert visited == list(pages)
    assert [p.item_name for p in products] == ["A1", "A2", "B1"]


@pytest.mark.parametrize(
    ("path", "tags", "expected"),
    [
        (
            "womens/categories/clothing/sweatshirts-and-sweatpants/hoodies",
            ["Womens", "Bottoms", "Sweaters"],
            ["Womens", "Sweaters"],
        ),
        (
            "mens/categories/clothing/sweatshirts-and-sweatpants/sweatpants-and-sweatshorts",
            ["Mens", "Bottoms", "Sweaters"],
            ["Mens", "Bottoms"],
        ),
        (
            "womens/categories/clothing/pajamas-and-intimates/pajama-tops",
            ["Womens", "Sleepwear", "Tops", "Underwear"],
            ["Womens", "Sleepwear", "Tops"],
        ),
        (
            "womens/categories/clothing/pajamas-and-intimates/bras",
            ["Womens", "Underwear"],
            ["Womens", "Underwear"],
        ),
    ],
)
def test_a_folder_name_does_not_give_a_page_the_wrong_type(
    monkeypatch, path: str, tags: list[str], expected: list[str]
) -> None:
    seen: list[list[str]] = []

    async def fake_scrape(self, page, url, tags, *args, **kwargs):
        seen.append(tags)
        return []

    monkeypatch.setattr(CardScraper, "scrape", fake_scrape)
    url = f"https://www.jcrew.com/plp/{path}"

    asyncio.run(get_scraper_for_store("JCrew").scrape(None, url, tags))

    assert seen == [expected]


def _store() -> dict:
    stores = json.loads(STORES.read_text(encoding="utf-8"))["stores"]
    return next(s for s in stores if s["name"] == "JCrew")


def test_every_listed_page_gets_a_clothing_type_tag() -> None:
    extractor, normalizer = TagExtractor(), TagNormalizer()
    types = set(extractor.rules["category"])
    listed = _store()["category_allow_list"]

    assert len(set(listed)) == len(listed)
    # The petite page holds every type: its products get them from their names.
    assert [
        u for u in listed if not types & set(normalizer.normalize(extractor.extract(url=u)))
    ] == ["https://www.jcrew.com/dplp/womens-petite-clothing"]


def test_listed_pages_are_clothing_pages_that_robots_allows() -> None:
    listed = _store()["category_allow_list"]
    left_out = ("sale", "gift", "trend", "accessor", "slippers", "sunglasses", "necessities", ",")

    assert [u for u in listed if "/categories/clothing/" not in u] == [
        "https://www.jcrew.com/dplp/womens-petite-clothing"
    ]
    assert [u for u in listed if any(word in u for word in left_out)] == []
