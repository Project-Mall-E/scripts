"""Tests for utils.urls."""

import pytest

from get_store_url_and_tags.utils.urls import abs_url, normalize_url, same_site

BASE = "https://www.ae.com/us/en/"


@pytest.mark.parametrize(
    ("href", "expected"),
    [
        ("/women/jeans", "https://www.ae.com/women/jeans"),
        ("women/jeans", "https://www.ae.com/us/en/women/jeans"),
        ("//cdn.x.com/a", "https://cdn.x.com/a"),
        ("https://other.com/p", "https://other.com/p"),
        ("?page=2", "https://www.ae.com/us/en/?page=2"),
        ("javascript:void(0)", None),
        ("JavaScript:void(0)", None),
        ("mailto:a@b.com", None),
        ("tel:123", None),
        ("data:text/html,x", None),
        ("#top", None),
        ("", None),
        (None, None),
    ],
)
def test_abs_url(href: str | None, expected: str | None) -> None:
    assert abs_url(href, BASE) == expected


@pytest.mark.parametrize(
    ("url", "domain", "expected"),
    [
        ("https://ae.com/a", "ae.com", True),
        ("https://www.ae.com/a", "ae.com", True),
        ("https://shop.ae.com/a", "ae.com", True),
        ("https://WWW.AE.COM/a", "ae.com", True),
        ("https://mae.com/a", "ae.com", False),
        ("https://ae.com.evil.net/a", "ae.com", False),
        ("https://thereformation.com/a", "reformation.com", False),
        ("https://evil.net/ae.com", "ae.com", False),
        ("https://ae.com:8080/a", "ae.com", True),
        ("/relative", "ae.com", False),
        ("", "ae.com", False),
    ],
)
def test_same_site(url: str, domain: str, expected: bool) -> None:
    assert same_site(url, domain) is expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://WWW.AE.com/Women/", "https://www.ae.com/Women"),
        ("https://ae.com/a#frag", "https://ae.com/a"),
        ("https://ae.com/a?utm_source=x&id=1&gclid=2&fbclid=3", "https://ae.com/a?id=1"),
        ("https://ae.com/a?UTM_Medium=x", "https://ae.com/a"),
        ("https://ae.com/a?color=red", "https://ae.com/a?color=red"),
        ("https://ae.com/", "https://ae.com"),
    ],
)
def test_normalize_url(url: str, expected: str) -> None:
    assert normalize_url(url) == expected


def test_normalize_url_drops_the_express_menu_parameter() -> None:
    url = "https://www.express.com/womens-clothing/dresses/cat550007?ICID=TN_W_DRESSES&page=2"
    assert normalize_url(url) == "https://www.express.com/womens-clothing/dresses/cat550007?page=2"
