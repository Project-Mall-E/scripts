"""Size ranges from page addresses, names and sizes, and the size normalizer."""

import pytest

from get_store_url_and_tags.models import Product
from get_store_url_and_tags.scraping.orchestrator import _prepare
from get_store_url_and_tags.tagging.size_ranges import (
    apply_size_ranges,
    name_size_ranges,
    page_size_ranges,
    sizes_size_ranges,
)
from get_store_url_and_tags.tagging.sizes import normalize_size


@pytest.mark.parametrize(
    "store,name,expected",
    [
        ("PrincessPolly", "Ravyn Skort Black Curve", ["plus"]),
        ("PrincessPolly", "Sadee Mini Dress Red Petite", ["petite"]),
        ("PrincessPolly", "Khane Low Rise Wide Leg Pant Black Tall", ["tall"]),
        ("Nike", "Nike Sportswear Tech Fleece Women's Joggers (Plus Size)", ["plus"]),
        ("JCrew", "Petite midi skirt in compact cotton poplin", ["petite"]),
        ("JCrew", "Tall Garçon classic shirt in Irish linen", ["tall"]),
        ("Gymshark", "Training Straight Leg Tall Leggings", ["tall"]),
        ("Gymshark", "Track Pants Tall", ["tall"]),
        ("Gymshark", "Lightweight Pant Tall - Black", ["tall"]),
        ("Gap", "Maternity Nursing Bra", ["maternity"]),
        ("Gap", "Big & Tall Essential Tee", ["big-tall"]),
        ("Gap", "Women's Petite Trouser", ["petite"]),
        ("JCrew", "Petite Plume™ women's pajama set", []),
        ("Nike", "Nike Air Max Plus", []),
        ("Nike", "Nike Zoom Vomero Plus Women's Shoes", []),
        ("AloYoga", "ALO Malibu Tall Boot - Black", []),
        ("AmericanEagle", "Teleties Petite Claw Clip", []),
        ("AmericanEagle", "Petite Claw Clip", []),
        ("Abercrombie", "Curve Love High Rise Barrel Jean", []),
        ("Abercrombie", "High Rise Jean Curve", []),
        ("AmericanEagle", "AE Big Hug Waffle Short", []),
        ("Nike", "Nike Big Kids' T-Shirt", []),
        ("PrincessPolly", "Petite Floral Mini Dress", []),
        ("Skims", "SOFT LOUNGE petite long slip dress", ["petite"]),
        ("JCrew", "SOFT LOUNGE petite long slip dress", []),
    ],
)
def test_name_size_ranges(store, name, expected):
    assert name_size_ranges(store, name) == expected


@pytest.mark.parametrize(
    "store,url,expected",
    [
        ("PrincessPolly", "https://p.com/collections/curve-dresses", ["plus"]),
        ("PrincessPolly", "https://p.com/collections/new-curve", ["plus"]),
        ("PrincessPolly", "https://p.com/collections/princess-polly-petite", ["petite"]),
        ("PrincessPolly", "https://p.com/collections/princess-polly-tall", ["tall"]),
        ("Abercrombie", "https://a.com/shop/us/womens-curve-love-bottoms", []),
        ("Abercrombie", "https://a.com/shop/us/mens-tall-tops-tops", ["tall"]),
        ("Skims", "https://skims.com/collections/maternity-bras", ["maternity"]),
        ("Nike", "https://nike.com/w/womens-plus-size-clothing-6rive", ["plus"]),
        ("Nike", "https://nike.com/w/mens-big-tall-clothing-7y", ["big-tall"]),
        ("Nike", "https://nike.com/w/air-max-plus-shoes", []),
        ("OldNavy", "https://o.com/browse/women/plus?cid=1", ["plus"]),
        ("Gap", "https://g.com/browse/women/maternity?cid=2", ["maternity"]),
        ("AE", "https://ae.com/c/women/tall-boots", []),
        ("AE", "https://ae.com/c/women/tops", []),
    ],
)
def test_page_size_ranges(store, url, expected):
    assert page_size_ranges(store, url) == expected


@pytest.mark.parametrize(
    "label,hints,expected",
    [
        ("XX-Large", {}, ("letter", "XXL")),
        ("2XL", {}, ("letter", "XXL")),
        ("2X", {}, ("letter", "2X")),
        ("xs", {}, ("letter", "XS")),
        ("XLT", {}, ("letter", "XLT")),
        ("18W", {}, ("numeric", "18W")),
        ("00", {}, ("numeric", "00")),
        ("0", {}, ("numeric", "0")),
        ("32x30", {}, ("waist", "32x30")),
        ("W31", {}, ("waist", "31")),
        ("34", {"waist": True}, ("waist", "34")),
        ("2T", {}, ("toddler", "2T")),
        ("6-12M", {}, ("baby", "6-12M")),
        ("3 Months", {}, ("baby", "3M")),
        ("One Size", {}, ("one-size", "one-size")),
        ("12", {"gender": "kids"}, ("kids", "12")),
        ("7.5", {"shoe": True, "gender": "womens"}, ("shoe-women", "7.5")),
        ("11", {"shoe": True, "gender": "mens"}, ("shoe-men", "11")),
        ("3.5Y", {"shoe": True}, ("shoe-kids", "3.5Y")),
        ("M 9 / W 10.5", {"shoe": True, "gender": "womens"}, ("shoe-women", "10.5")),
        ("M 9 / W 10.5", {"shoe": True, "gender": "mens"}, ("shoe-men", "9")),
        ("M 9 / W 10.5", {"shoe": True}, None),
        ("8", {"shoe": True}, None),
        ("Ruby", {}, None),
    ],
)
def test_normalize_size(label, hints, expected):
    assert normalize_size(label, **hints) == expected


def _size(label, in_stock=True):
    system, value = normalize_size(label)
    return {"label": label, "system": system, "value": value, "in_stock": in_stock}


@pytest.mark.parametrize(
    "labels,tags,expected",
    [
        (["1X"], ["Womens"], ["plus"]),
        (["18W"], ["Womens"], ["plus"]),
        (["XXL", "16"], ["Womens"], []),
        (["3XL"], ["Mens"], ["big-tall"]),
        (["LT"], ["Mens"], ["big-tall"]),
        (["XXL"], ["Mens"], []),
        (["2X"], ["Mens"], []),
        (["2X"], ["Womens", "Kids"], []),
    ],
)
def test_sizes_size_ranges(labels, tags, expected):
    assert sizes_size_ranges([_size(x) for x in labels], tags) == expected


@pytest.mark.parametrize("in_stock", [False, None])
def test_a_size_not_in_stock_gives_no_range(in_stock):
    assert sizes_size_ranges([_size("2X", in_stock)], ["Womens"]) == []


def _product(name, url, **extra):
    return Product(
        store="PrincessPolly",
        item_name=name,
        item_image_links=[],
        item_link="https://p.com/products/a",
        price=None,
        tags=["Womens"],
        categories=[{"url": url, "tags": []}],
        **extra,
    )


class _Check:
    def apply(self, products):
        return products


class _Scraper:
    def style_group_id(self, product):
        return None


def test_prepare_keeps_the_pages_of_a_product_apart_and_can_run_twice():
    found = [
        _product("Gigi Skort Curve", "https://p.com/collections/skirts"),
        _product(
            "Gigi Skort Curve", "https://p.com/collections/curve-bottoms", sizes=[_size("1X")]
        ),
    ]
    first = _prepare(found, _Scraper(), _Check())[0]
    assert _prepare(found, _Scraper(), _Check())[0] == first
    apply_size_ranges(first)
    (product,) = first
    assert product.size_ranges == ["plus"]
    assert product.sized_ranges == ["plus"]
    assert [c.get("size_ranges") for c in product.categories] == [None, ["plus"]]
    # The cards as scraped are not changed, so the next save starts from the same data.
    assert "size_ranges" not in found[1].categories[0]
