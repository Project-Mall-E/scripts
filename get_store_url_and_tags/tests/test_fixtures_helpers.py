"""Tests for fixtures.py: safe file names and the fixture HTML cleaner."""

from get_store_url_and_tags.fixtures import (
    MAX_STEM_LENGTH,
    clean_html_for_fixture,
    dump_file_name,
    fixture_file_name,
    safe_stem,
    store_slug,
)


def test_store_slug_drops_punctuation() -> None:
    assert store_slug("Altar'dState") == "altardstate"
    assert store_slug("American Eagle") == "americaneagle"


def test_long_url_gives_a_valid_dump_file_name() -> None:
    url = "https://www.shop.com/c/" + "very-long-category-name/" * 20 + "?q=" + "x" * 400
    assert len(url) > 400
    name = dump_file_name(url)
    assert len(name.encode()) < 255
    assert "/" not in name
    assert name.endswith("-dump.html")


def test_dump_names_differ_when_only_the_query_differs() -> None:
    base = "https://www.shop.com/c/" + "a" * 300
    assert dump_file_name(base + "?page=1") != dump_file_name(base + "?page=2")


def test_dump_name_has_no_path_separator_for_odd_characters() -> None:
    assert "/" not in dump_file_name("https://shop.com/a b/c%2Fd?x=y&z=../../etc")


def test_safe_stem_keeps_short_clean_text() -> None:
    assert safe_stem("tops-cat10025") == "tops-cat10025"


def test_safe_stem_hashes_long_text_to_a_fixed_limit() -> None:
    one = safe_stem("a" * 500)
    two = safe_stem("a" * 499 + "b")
    assert len(one) <= MAX_STEM_LENGTH
    assert one != two


def test_fixture_file_name_uses_last_two_path_words() -> None:
    assert fixture_file_name("https://www.ae.com/us/en/c/men/tops/cat10025") == "tops-cat10025.html"


def test_fixture_file_name_for_a_bare_domain() -> None:
    assert fixture_file_name("https://www.ae.com/").endswith(".html")


def test_clean_html_drops_scripts_styles_and_handlers_but_keeps_json_data() -> None:
    html = (
        '<html><head><script src="https://track.example/t.js"></script>'
        "<style>.a{color:red}</style><meta name='x' content='y'></head>"
        '<body onload="track()"><!-- note --><div style="color:red" class="card" nonce="abc">'
        '<script type="application/ld+json">{"@type": "Product"}</script>'
        "<span>Shirt</span></div></body></html>"
    )
    cleaned = clean_html_for_fixture(html)
    assert "track.example" not in cleaned
    assert "color:red" not in cleaned
    assert "onload" not in cleaned
    assert "nonce" not in cleaned
    assert "note" not in cleaned
    assert '"@type": "Product"' in cleaned
    assert "<span>Shirt</span>" in cleaned
    assert 'class="card"' in cleaned
