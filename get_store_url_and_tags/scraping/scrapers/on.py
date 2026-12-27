"""On (on.com) shoe listing scraper.

A category page shows its first 50 shoes. Its "Show more" link points to the same address with
`?page=2`, which robots.txt allows and which the server answers with the list from the start, so
paging follows the link and clicks nothing.

A card is one colour of a shoe. It also links to the other colours, which are not read.
"""

from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from bs4.element import Tag

from ...utils.urls import abs_url
from ..card_scraper import CardScraper

STORE_NAME = "On"
CARD = 'article[data-test-id^="productCard-"]'
# The numbers at the end of these class names change between releases of the site.
PRICE = '[data-test-id="productPrice"] [class*="_price_"]'
ORIGINAL_PRICE = '[data-test-id="productPrice"] [class*="_basePrice_"]'
MAIN_LINK = 'a[data-wk-name="productCardLink"]'
SHOW_MORE = 'a[aria-label="Show more products"]'
# The image server is asked for this size instead of the largest one the card offers.
LARGEST, WANTED = "w=1500&h=1500", "w=1000&h=1000"


class OnScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.on.com"

    card_selectors = [CARD]
    link_selectors = [MAIN_LINK]
    ready_selector = f'{CARD} [data-test-id="productPrice"]'

    def extract_name(self, card: Tag) -> str | None:
        """The model and what it is for, for example "Cloud 6, Women – All-day comfort".

        The model alone is the same for the women's and the men's shoe.
        """
        title = card.select_one('[data-test-id="productTitle"]')
        if title is None or not title.get_text(strip=True):
            return None
        summary = card.select_one('[data-test-id="productSummary"]')
        parts = (e.get_text(" ", strip=True) for e in (title, summary) if e is not None)
        return ", ".join(p for p in parts if p)

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the original price in front of it on a marked-down card."""
        current = card.select_one(PRICE)
        if current is None or not current.get_text(strip=True):
            return None
        original = card.select_one(ORIGINAL_PRICE)
        parts = (e.get_text(strip=True) for e in (original, current) if e is not None)
        return " ".join(p for p in parts if p)

    def extract_images(self, card: Tag) -> list[str]:
        """This colour's photos: the card outside the main link holds the other colours' swatches."""
        main = card.select_one(MAIN_LINK)
        if main is None:
            return []
        return [url.replace(LARGEST, WANTED) for url in super().extract_images(main)]

    def next_page_url(self, soup: BeautifulSoup, current_url: str) -> str | None:
        """The "Show more" link, when it is a later part of this same category."""
        link = soup.select_one(SHOW_MORE)
        url = abs_url(str(link.get("href") or ""), current_url) if link else None
        if not url:
            return None
        here, there = urlsplit(current_url), urlsplit(url)
        same_category = (there.netloc, there.path) == (here.netloc, here.path)
        return url if same_category and set(parse_qs(there.query)) == {"page"} else None
