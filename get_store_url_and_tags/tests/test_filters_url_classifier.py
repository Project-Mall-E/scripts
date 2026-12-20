"""Tests for filters.url_classifier."""

from get_store_url_and_tags.filters.url_classifier import URLClassifier


def test_classifier_constructor() -> None:
    c = URLClassifier(
        extra_category_patterns=[r"/extra/"],
        extra_exclude_patterns=[r"/exclude/"],
        max_path_depth=3,
    )
    assert c._max_path_depth == 3


def test_is_category_url_invalid_empty() -> None:
    c = URLClassifier()
    assert c.is_category_url("") is False
    assert c.is_category_url(None) is False


def test_is_category_url_not_http() -> None:
    c = URLClassifier()
    assert c.is_category_url("ftp://example.com/womens") is False
    assert c.is_category_url("example.com/womens") is False


def test_is_category_url_excluded_extension() -> None:
    c = URLClassifier()
    assert c.is_category_url("https://example.com/page.pdf") is False
    assert c.is_category_url("https://example.com/image.jpg") is False
    assert c.is_category_url("https://example.com/script.js") is False


def test_is_category_url_fragment_or_query_only() -> None:
    c = URLClassifier()
    base = "https://example.com/"
    assert c.is_category_url("https://example.com/#section", base) is False
    assert c.is_category_url("https://example.com/", base) is False


def test_is_category_url_path_prefix_mismatch() -> None:
    c = URLClassifier()
    base = "https://example.com/en"
    assert c.is_category_url("https://example.com/fr/womens", base) is False


def test_is_category_url_max_path_depth() -> None:
    c = URLClassifier(max_path_depth=2)
    base = "https://example.com/"
    # /a/b/c has 3 segments
    assert c.is_category_url("https://example.com/a/b/c/womens", base) is False


def test_is_category_url_exclude_pattern() -> None:
    c = URLClassifier()
    assert c.is_category_url("https://example.com/login") is False
    assert c.is_category_url("https://example.com/cart") is False
    assert c.is_category_url("https://example.com/account") is False


def test_is_category_url_category_match() -> None:
    c = URLClassifier()
    assert c.is_category_url("https://example.com/womens/tops") is True
    assert c.is_category_url("https://example.com/shop/jeans") is True
    assert c.is_category_url("https://example.com/collection/sale") is True


def test_is_category_url_no_match() -> None:
    c = URLClassifier()
    assert c.is_category_url("https://example.com/random/page") is False


def test_is_category_url_strips_fragment_before_check() -> None:
    c = URLClassifier()
    # URL with # still has /womens/ in path so can match
    assert c.is_category_url("https://example.com/womens/tops#section") is True


def test_filter_category_urls_deduplication() -> None:
    c = URLClassifier()
    urls = [
        "https://example.com/womens/tops",
        "https://example.com/womens/tops/",
        "https://example.com/womens/tops#x",
    ]
    result = c.filter_category_urls(urls)
    assert len(result) == 1


def test_filter_category_urls_mixed() -> None:
    c = URLClassifier()
    urls = [
        "https://example.com/womens/tops",
        "https://example.com/login",
        "https://example.com/mens/jeans",
    ]
    result = c.filter_category_urls(urls)
    assert len(result) == 2
    assert "https://example.com/womens/tops" in result
    assert "https://example.com/mens/jeans" in result
    assert "https://example.com/login" not in result


def test_filter_category_urls_empty() -> None:
    c = URLClassifier()
    assert c.filter_category_urls([]) == []


def test_is_category_url_opens_no_files() -> None:
    from unittest.mock import patch

    c = URLClassifier()
    with patch("builtins.open") as mock_open:
        assert c.is_category_url("https://example.com/womens/tops") is True
    mock_open.assert_not_called()


def test_product_pages_rejected() -> None:
    c = URLClassifier()
    base = "https://www.thereformation.com/"
    for u in [
        "https://www.thereformation.com/products/gene-dress/0103940.html",
        "https://shop.example.com/product/blue-dress",
        "https://shop.example.com/p/12345",
        "https://shop.example.com/womens-dresses/item-1234567.html",
    ]:
        assert c.is_category_url(u, base if "reformation" in u else None) is False, u
    assert c.product_rejected == 4


def test_category_pages_kept() -> None:
    c = URLClassifier()
    for u in [
        "https://www.ae.com/us/en/c/women/tops",
        "https://www.loft.com/dresses/cat1",
        "https://www.coach.com/shop/women/handbags",
        "https://www.thereformation.com/dresses",
        "https://www.thereformation.com/collections/new-arrivals",
    ]:
        assert c.is_category_url(u) is True, u
    assert c.product_rejected == 0


def test_extra_category_patterns_allow_product_paths() -> None:
    c = URLClassifier(extra_category_patterns=[r"/products/"])
    assert c.is_category_url("https://x.com/products/dresses") is True


def test_filter_logs_product_count(caplog) -> None:
    import logging

    c = URLClassifier()
    with caplog.at_level(logging.INFO):
        out = c.filter_category_urls(
            ["https://x.com/products/a-dress/1.html", "https://x.com/dresses"]
        )
    assert out == ["https://x.com/dresses"]
    assert "1 rejected as product pages" in caplog.text
