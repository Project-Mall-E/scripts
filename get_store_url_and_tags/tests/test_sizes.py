"""Sizes and stock: the Shopify product feed, the product page JSON-LD and the normalizing step."""

import json
import logging
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from bs4 import BeautifulSoup

from get_store_url_and_tags.models import Product, StoreLink
from get_store_url_and_tags.scraping.orchestrator import ScrapingOrchestrator
from get_store_url_and_tags.scraping.pdp import apply_pdp, parse_jsonld_product
from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store
from get_store_url_and_tags.scraping.shopify_sizes import product_handle, variant_sizes
from get_store_url_and_tags.tagging.sizes import merge_sizes, normalize_size, normalized_sizes
from get_store_url_and_tags.utils.crawl_guard import CrawlGuard


def _product(sizes=(), tags=(), link="https://shop.example.com/products/a") -> Product:
    return Product(
        store="S",
        item_name="Shirt",
        item_image_links=[],
        item_link=link,
        price="$40",
        tags=list(tags),
        sizes=[{"label": label, "in_stock": True} for label in sizes],
    )


def _by_label(sizes):
    return {s["label"]: s["in_stock"] for s in sizes}


def test_merge_sizes_keeps_any_stock_and_does_not_guess():
    pairs = [("S", False), ("S", True), ("M", False), ("M", False), ("L", False), ("L", None)]
    assert _by_label(merge_sizes([*pairs, ("XL", None), (" ", True)])) == {
        "S": True,
        "M": False,
        "L": None,
        "XL": None,
    }


@pytest.mark.parametrize(
    ("label", "values"),
    [
        ("XS/S", ["XS", "S"]),
        ("S/M", ["S", "M"]),
        ("L/XL", ["L", "XL"]),
        ("XL / XXL", ["XL", "XXL"]),
        ("1XL", ["XL"]),
        ("1XLT", ["XLT"]),
        ("6XLT", ["6XLT"]),
    ],
)
def test_combined_and_numbered_letter_labels(label, values):
    product = _product(tags=["Mens"])
    product.sizes = [{"label": label, "in_stock": False}]
    product.sizes = normalized_sizes(product)
    assert product.sizes == [
        {"label": label, "in_stock": False, "system": "letter", "value": v} for v in values
    ]
    assert normalized_sizes(product) == product.sizes  # a second call adds nothing


@pytest.mark.parametrize("stock", [True, False, None])
def test_both_values_of_a_combined_label_have_its_stock(stock):
    product = _product()
    product.sizes = [{"label": "XS/S", "in_stock": stock}]
    assert [(s["value"], s["in_stock"]) for s in normalized_sizes(product)] == [
        ("XS", stock),
        ("S", stock),
    ]


@pytest.mark.parametrize(("label", "tags"), [("S/M", ["Shoes"]), ("5/6", ["Kids"]), ("S/Red", [])])
def test_a_label_that_is_not_two_letter_sizes_stays_unknown(label, tags):
    assert [(s["system"], s["value"]) for s in normalized_sizes(_product([label], tags))] == [
        (None, None)
    ]


@pytest.mark.parametrize("label", ["Oversized Fit", "Regular Fit", "Cropped Fit"])
def test_brandy_melville_fit_labels_are_one_size(label):
    assert normalize_size(label, store="BrandyMelville") == ("one-size", "one-size")
    assert normalize_size(label, store="AloYoga") is None


def test_the_shopify_placeholder_is_not_a_size():
    assert merge_sizes([("Default Title", True), ("default title", False)]) == []


@pytest.mark.parametrize(
    ("link", "handle"),
    [
        ("https://edikted.com/products/Blue-Top?variant=1", "blue-top"),
        ("https://x.com/collections/tops/products/red-top/", "red-top"),
        ("https://x.com/collections/tops", None),
        (None, None),
    ],
)
def test_product_handle(link, handle):
    assert product_handle(link) == handle


@pytest.mark.parametrize("name", ["Size", "SIze", "Taglia "])
def test_variant_sizes_reads_the_size_option_at_its_position(name):
    product = {
        "options": [{"name": "Color", "position": 1}, {"name": name, "position": 2}],
        "variants": [
            {"option1": "Black", "option2": "XS", "available": False},
            {"option1": "Ivory", "option2": "XS", "available": True},
            {"option1": "Black", "option2": "S", "available": False},
            {"option1": "Black", "option2": "M"},
        ],
    }
    assert _by_label(variant_sizes(product)) == {"XS": True, "S": False, "M": None}


def test_variant_sizes_without_a_size_option():
    product = {"options": [{"name": "Amount", "position": 1}], "variants": [{"option1": "$25"}]}
    assert variant_sizes(product) == []


def _ld(node) -> str:
    return f'<script type="application/ld+json">{json.dumps(node)}</script>'


def _offer(availability, **extra):
    return {"@type": "Offer", "price": 10, "availability": availability, **extra}


def test_jsonld_product_group_with_variants():
    group = {
        "@type": "ProductGroup",
        "name": "Top",
        "hasVariant": [
            {"@type": "Product", "size": "XS", "offers": [_offer("https://schema.org/InStock")]},
            {"@type": "Product", "size": "S", "offers": _offer("OutOfStock")},
            {"@type": "Product", "size": "M", "offers": {"@type": "Offer", "price": 9}},
        ],
    }
    facts = parse_jsonld_product(_ld(group))
    assert _by_label(facts["sizes"]) == {"XS": True, "S": False, "M": None}
    assert facts["name"] == "Top" and facts["in_stock"] is True and facts["sale_price"] == 9


@pytest.mark.parametrize(
    ("page_url", "expected", "colour"),
    [
        ("https://x.com/products/legging-navy", {"S": True}, "Navy"),
        ("https://x.com/products/legging-dark-navy", {"S": False, "M": True}, "Dark Navy"),
        ("https://x.com/products/legging", {"S": None, "M": None}, None),
    ],
)
def test_jsonld_group_of_several_colours_keeps_the_colour_of_the_page(page_url, expected, colour):
    variants = [
        {"@type": "Product", "color": c, "size": size, "offers": _offer(stock)}
        for c, size, stock in [
            ("Navy", "S", "InStock"),
            ("Dark Navy", "S", "OutOfStock"),
            ("Dark Navy", "M", "InStock"),
        ]
    ]
    facts = parse_jsonld_product(_ld({"@type": "ProductGroup", "hasVariant": variants}), page_url)
    assert _by_label(facts["sizes"]) == expected
    assert facts["color_name"] == colour and facts["sale_price"] == 10


@pytest.mark.parametrize(
    ("node", "expected"),
    [
        ({"size": "One Size", "offers": _offer("InStock")}, {"One Size": True}),
        ({"size": {"@type": "SizeSpecification", "name": "L"}}, {"L": None}),
        (
            {"offers": [_offer("InStock", size="S"), _offer("SoldOut", itemOffered={"size": "M"})]},
            {"S": True, "M": False},
        ),
        ({"offers": [_offer("InStock")]}, {}),
    ],
)
def test_jsonld_product_sizes(node, expected):
    facts = parse_jsonld_product(_ld({"@type": "Product", "name": "Top", **node}))
    assert _by_label(facts["sizes"]) == expected


def test_a_product_page_without_sizes_keeps_those_from_the_listing():
    product = _product(sizes=["XS"])
    apply_pdp(product, parse_jsonld_product(_ld({"@type": "Product", "name": "Top"})))
    assert [s["label"] for s in product.sizes] == ["XS"]


@pytest.mark.parametrize(
    ("label", "gender", "shoe", "expected"),
    [
        ("US 4", "womens", False, ("numeric", "4")),
        ("SHOE US 7", "womens", False, ("shoe-women", "7")),
        ("3.5M/5W", "womens", False, ("shoe-women", "5")),
        ("3.5M/5W", "mens", True, ("shoe-men", "3.5")),
        ("3.5M/5W", None, True, None),
        ("IPHONE 15", "womens", False, None),
        ("8", "womens", True, ("shoe-women", "8")),
        ("8.0", "womens", True, ("shoe-women", "8")),
        ("8.0W", "womens", True, ("shoe-women", "8")),
        ("8.5W", "womens", True, ("shoe-women", "8.5")),
        ("8W", "womens", True, ("shoe-women", "8")),
        ("10.0W", "mens", True, ("shoe-men", "10")),
        ("8W", None, True, None),
        *[(f"{n}W", "kids", True, ("shoe-kids", str(n))) for n in range(1, 13)],
        *[(f"{n}.0T", "kids", True, ("shoe-kids", str(n))) for n in range(8, 13)],
        ("2T", "kids", False, ("toddler", "2T")),
        ("7C", "kids", True, ("shoe-kids", "7C")),
        ("1.0C", "kids", True, ("shoe-kids", "1C")),
        ("3.5Y", "kids", True, ("shoe-kids", "3.5Y")),
        ("10.0", "womens", False, ("numeric", "10")),
    ],
)
def test_normalize_store_labels(label, gender, shoe, expected):
    assert normalize_size(label, gender, shoe=shoe) == expected


@pytest.mark.parametrize("number", [1, 2, 3, 4, 5, 6, 7, 13])
def test_a_steve_madden_c_label_is_the_size_of_its_chart(number):
    assert normalize_size(f"{number}.0C", "kids", shoe=True, store="SteveMadden") == (
        "shoe-kids",
        str(number),
    )


@pytest.mark.parametrize(
    ("tags", "labels", "expected"),
    [
        (
            ["Womens", "Shoes"],  # wide calf boot
            ["5.0W", "8.5W", "14.0W", "7.5"],
            [("shoe-women", "5"), ("shoe-women", "8.5"), ("shoe-women", "14"),
             ("shoe-women", "7.5")],
        ),
        (
            ["Kids", "Shoes"],  # kids' shoe
            ["13.0C", "1.0C", "7.0C", "11W", "7"],
            [("shoe-kids", "13"), ("shoe-kids", "1"), ("shoe-kids", "7"), ("shoe-kids", "11"),
             ("shoe-kids", "7")],
        ),
        (
            ["Kids", "Toddler", "Shoes"],  # toddler shoe
            ["8.0T", "12.0T"],
            [("shoe-kids", "8"), ("shoe-kids", "12")],
        ),
    ],
)  # fmt: skip
def test_normalized_sizes_of_steve_madden_shoes(tags, labels, expected):
    product = _product(labels, tags)
    product.store = "SteveMadden"
    sizes = normalized_sizes(product)
    assert [s["label"] for s in sizes] == labels
    assert [(s["system"], s["value"]) for s in sizes] == expected


def test_a_waist_with_point_zero_is_still_a_waist():
    assert normalized_sizes(_product(["28.0"], ["Womens", "Jeans"]))[0]["system"] == "waist"


def test_normalized_sizes_reads_a_bare_number_by_the_product_tags():
    jeans = normalized_sizes(_product(["28", "4"], ["Womens", "Jeans"]))
    assert [(s["system"], s["value"]) for s in jeans] == [("waist", "28"), ("numeric", "4")]
    shoe = normalized_sizes(_product(["8"], ["Mens", "Shoes"]))
    assert [(s["system"], s["value"]) for s in shoe] == [("shoe-men", "8")]


class FeedPage:
    """A browser page that shows one JSON feed, or HTML, for each URL."""

    def __init__(self, pages):
        self.pages, self.opened, self._html = pages, [], ""
        self.mouse = AsyncMock()

    async def goto(self, url, **_kwargs):
        self.opened.append(url)
        self._html = self.pages[url]
        return type("R", (), {"status": 200})()

    async def content(self):
        return self._html

    async def wait_for_selector(self, *_args, **_kwargs):
        return None


CATEGORY = "https://edikted.com/collections/tops"
FEED = "https://edikted.com/products.json?limit=250&page=1"
FEED_2 = "https://edikted.com/products.json?limit=250&page=2"
FEED_END = "https://edikted.com/products.json?limit=250&page=3"


def _card(handle: str) -> str:
    return (
        f'<product-card class="product-card"><a class="product-card__image" '
        f'href="/products/{handle}"></a><div class="product-card__title">{handle}</div>'
        f'<div class="product-card__price">$20</div></product-card>'
    )


def _listing(*handles: str) -> str:
    cards = "".join(_card(h) for h in handles)
    return f'<html><body><div class="collection__products-list">{cards}</div></body></html>'


def _feed(**stock) -> str:
    products = [
        {
            "handle": handle,
            "options": [{"name": "Size", "position": 1}],
            "variants": [{"option1": label, "available": True} for label in labels],
        }
        for handle, labels in stock.items()
    ]
    return f"<html><body><pre>{json.dumps({'products': products})}</pre></body></html>"


async def _run(pages, allowed=True, budget=None):
    page = FeedPage(pages)
    pool = type("Pool", (), {})()

    class Context:
        async def __aenter__(self):
            return page

        async def __aexit__(self, *_exc):
            return False

    pool.page = lambda **_kwargs: Context()
    robots = AsyncMock()
    robots.is_allowed.return_value = allowed
    robots.crawl_delay.return_value = None
    orchestrator = ScrapingOrchestrator(
        pool=pool,
        robots_checker=robots,
        guard=CrawlGuard(delay_min=0, delay_max=0, default_budget=budget),
    )
    urls = [u for u in pages if u.startswith(CATEGORY) or u.endswith("/bottoms")]
    entries = [StoreLink(name="Edikted", url=u, tags=["Womens", "Tops"]) for u in urls]
    with patch("asyncio.sleep", new_callable=AsyncMock):
        products = await orchestrator.run(entries, sequential=True)
    stats = orchestrator.store_stats["Edikted"]
    return {p.item_name: p for p in products}, page.opened, stats


async def test_the_feed_is_read_once_and_gives_each_product_its_sizes(caplog):
    bottoms = "https://edikted.com/collections/bottoms"
    pages = {
        CATEGORY: _listing("a", "b"),
        bottoms: _listing("c"),
        FEED: _feed(a=["XS", "Weird"]),  # short, and not the last page
        FEED_2: _feed(c=["M"]),
        FEED_END: _feed(),
    }
    with caplog.at_level(logging.WARNING):
        products, opened, stats = await _run(pages)
    assert opened == [CATEGORY, FEED, FEED_2, FEED_END, bottoms]
    assert products["a"].sizes == [
        {"label": "XS", "in_stock": True, "system": "letter", "value": "XS"},
        {"label": "Weird", "in_stock": True, "system": None, "value": None},
    ]
    assert products["b"].sizes == []  # not in the feed
    assert [s["label"] for s in products["c"].sizes] == ["M"]
    assert stats.products == 3 and stats.products_with_sizes == 2
    assert stats.pages_fetched == 5
    assert "'Weird' (1)" in caplog.text


@pytest.mark.parametrize(("allowed", "budget"), [(False, None), (True, 1)])
async def test_a_refused_feed_or_a_used_budget_leaves_the_sizes_empty(allowed, budget):
    pages = {CATEGORY: _listing("a"), FEED: _feed(a=["XS"])}
    products, opened, stats = await _run(pages, allowed=allowed, budget=budget)
    assert opened == [CATEGORY]
    assert products["a"].sizes == [] and stats.products_with_sizes == 0


FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize(
    ("store", "expected"),
    [
        ("aloyoga", {"S/M": True, "M/L": False}),
        ("edikted", {"XS": False, "S": True, "M": True, "L": False, "XL": False}),
        ("brandymelville", {"XS/S": True}),
        ("dolcevita", {"XS/S": False, "M/L": False, "XL/XXL": True}),
        (
            "stevemadden",
            {n: n == "6.5" for n in "5 5.5 6 6.5 7 7.5 8 8.5 9 9.5 10 11 12".split()},
        ),
    ],
)
def test_sizes_of_a_saved_feed_product(store, expected):
    product = json.loads((FIXTURES / store / "feed-product.json").read_text(encoding="utf-8"))
    assert _by_label(variant_sizes(product)) == expected


@pytest.mark.parametrize(
    "store", ["AloYoga", "BrandyMelville", "Edikted", "DolceVita", "SteveMadden", "PrincessPolly"]
)
def test_which_stores_read_the_feed(store):
    # Princess Polly's robots.txt disallows the feed with "?limit".
    assert get_scraper_for_store(store).shopify_size_feed is (store != "PrincessPolly")


def _parsed(store, path):
    soup = BeautifulSoup((FIXTURES / path).read_text(encoding="utf-8"), "html.parser")
    return get_scraper_for_store(store).parse_html(soup, [])


def test_gymshark_reads_each_card_its_own_sizes_from_the_page_data():
    first, second = _parsed("Gymshark", "gymshark/listing-sizes.html")
    shown = {"xs": True, "s": True, "m": True, "l": True, "xl": True}
    assert _by_label(first.sizes) == {"xxs": False, **shown, "xxl": True}
    assert _by_label(second.sizes) == {**shown, "xxl": False}


def test_altardstate_reads_sold_out_swatches():
    products = _parsed("Altar'dState", "altardstate/as-new-arrivals.html")
    skort = next(p for p in products if p.item_name == "Laney Boucle Mini Skort")
    assert _by_label(skort.sizes) == {
        **dict.fromkeys(["XXS", "XS", "S", "M", "L", "XL"], True),
        "XXL": False,
        "3XL": False,
    }


@pytest.mark.parametrize(
    ("store", "path"),
    [
        ("Gymshark", "gymshark/leggings-womens.html"),
        ("Edikted", "edikted/collections-tops.html"),
    ],
)
def test_a_card_without_size_data_has_an_empty_list(store, path):
    products = _parsed(store, path)
    assert products and all(p.sizes == [] for p in products)
