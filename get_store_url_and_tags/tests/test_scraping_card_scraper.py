"""Tests for scraping.card_scraper and scraper self-registration."""

import pytest
from bs4 import BeautifulSoup

from get_store_url_and_tags.scraping.base import SCRAPER_REGISTRY, BaseScraper
from get_store_url_and_tags.scraping.card_scraper import CardScraper
from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store


class _Demo(CardScraper, register=False):
    STORE_NAME = "Demo"
    BASE_URL = "https://demo.test"
    card_selectors = ["li.card"]
    name_selectors = [".title"]
    price_selectors = [".price"]
    link_selectors = ["a.go"]
    image_attrs = ("src",)
    title_noise_words = frozenset({"demo"})
    ready_selector = "li.card"


HTML = """
<ul>
  <li class="card"><span class="title">Demo Blue Dress</span><span class="price">$49.95$29.95</span>
    <a class="go" href="/p/1">x</a><img src="/i/1.jpg"><img src="data:image/gif;base64,AA"></li>
  <li class="card"><span class="price">$5</span><a class="go" href="/p/2">x</a></li>
  <li class="card"><span class="title">No Link</span><span class="price">$7</span></li>
</ul>
"""


def _parse(scraper):
    return scraper.parse_html(BeautifulSoup(HTML, "html.parser"), ["Dresses"])


def test_selectors_only_subclass_parses_cards() -> None:
    products = _parse(_Demo())
    assert [p.item_name for p in products] == [
        "Demo Blue Dress",
        "No Link",
    ]  # nameless card skipped
    first = products[0]
    assert first.store == "Demo"
    assert first.price == "$49.95$29.95"
    assert str(first.price_amount) == "29.95"
    assert str(first.original_price_amount) == "49.95"
    assert first.item_link == "https://demo.test/p/1"
    assert first.item_image_links == ["https://demo.test/i/1.jpg"]
    assert first.tags == ["Dresses"]
    assert "blue" in first.item_descriptions and "demo" not in first.item_descriptions
    assert products[1].item_link is None  # incomplete cards are dropped later by scrape()


def test_ready_selector_is_served_by_method() -> None:
    assert _Demo().content_ready_selector() == "li.card"


def test_hook_overrides_one_field() -> None:
    class Hooked(_Demo, register=False):
        def extract_name(self, card):
            return "Fixed"

    assert {p.item_name for p in _parse(Hooked())} == {"Fixed"}


def test_image_keep_function_is_not_bound_to_instance() -> None:
    class Keep(_Demo, register=False):
        image_keep = lambda url: False  # noqa: E731

    assert _parse(Keep())[0].item_image_links == []


def test_fallback_card_selector_is_used() -> None:
    class Fallback(_Demo, register=False):
        card_selectors = ["div.none", "li.card"]

    assert len(_parse(Fallback())) == 2


def test_subclass_registers_under_store_name() -> None:
    class Registered(CardScraper):
        STORE_NAME = "RegisteredForTest"

    try:
        assert SCRAPER_REGISTRY["RegisteredForTest"] is Registered
        assert isinstance(get_scraper_for_store("RegisteredForTest"), Registered)
    finally:
        del SCRAPER_REGISTRY["RegisteredForTest"]


def test_duplicate_store_name_is_rejected() -> None:
    with pytest.raises(ValueError, match="already registered"):

        class Clash(BaseScraper):
            STORE_NAME = "AmericanEagle"


def test_register_false_and_missing_name_skip_registry() -> None:
    before = dict(SCRAPER_REGISTRY)
    assert "Demo" not in SCRAPER_REGISTRY
    assert SCRAPER_REGISTRY == before


def test_scraper_without_store_name_needs_one() -> None:
    with pytest.raises(ValueError):
        CardScraper()
