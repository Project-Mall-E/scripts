"""Altar'd State: paging by "?start=" and robots.txt."""

from pathlib import Path

from bs4 import BeautifulSoup
from protego import Protego

from get_store_url_and_tags.config import load_config
from get_store_url_and_tags.scraping.scrapers.altardstate import AltardstateScraper

FIXTURE = Path(__file__).parent / "fixtures" / "altardstate" / "as-clothing-dresses.html"
ROBOTS = Path(__file__).parent / "data" / "robots" / "AltardState.txt"
DRESSES = "https://www.altardstate.com/as/clothing/dresses/"


def _soup(cards: int) -> BeautifulSoup:
    tiles = "".join(f'<div class="js-product-tile" data-pid="{n}"></div>' for n in range(cards))
    return BeautifulSoup(tiles, "html.parser")


def test_a_full_saved_page_leads_to_the_next_26():
    soup = BeautifulSoup(FIXTURE.read_text(), "html.parser")
    scraper = AltardstateScraper()

    assert len(scraper.parse_html(soup, ["Womens", "Dresses"])) == 26
    assert scraper.next_page_url(soup, DRESSES) == f"{DRESSES}?start=26"
    assert scraper.next_page_url(soup, f"{DRESSES}?start=26") == f"{DRESSES}?start=52"


def test_a_page_that_is_not_full_is_the_last():
    assert AltardstateScraper().next_page_url(_soup(25), f"{DRESSES}?start=208") is None


def test_robots_allows_the_listed_pages_and_paging_but_not_load_more():
    robots = Protego.parse(ROBOTS.read_text())
    store = next(s for s in load_config().stores if s.name == "Altar'dState")
    load_more = "https://www.altardstate.com/on/demandware.store/Sites-as/Search?start=26&sz=26"

    assert len(store.seed_urls) == 13
    for url in [*store.seed_urls, *(f"{u}?start=26" for u in store.seed_urls)]:
        assert robots.can_fetch(url, "ClothingAggregatorBot"), url
    assert not robots.can_fetch(load_more, "ClothingAggregatorBot")
