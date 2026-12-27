"""Gap, Old Navy and Banana Republic product listing scraper.

The three brands are sites of one company with one page design, so one parser reads them all and
each brand is a small subclass with its own store name and address.

A category page holds up to 200 cards, and a card stays empty until it has been on the screen, so
each empty card is scrolled to before the page is read. A "View N more" button adds the next
cards to the same page; after the last ones it reads "Back to top". Each scroll to the button and
click counts as one page of `max_pages`.

A product's link holds its id only in the query (`/browse/product.do?pid=<id>`), so the run
summary's "distinct links" warning is expected for these stores. The last three digits of an id
are the colour and the digits before them the style.

A card with a price range is saved with the low end, for the current price and for the price
before the discount, so a discount is never shown larger than it is.
"""

import asyncio
import re
from urllib.parse import parse_qs, urlsplit

from bs4.element import Tag
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from ...models import Product
from ...utils.logger import get_logger
from ..card_scraper import CardScraper

logger = get_logger(__name__)

CARD = 'div[data-testid="plp_product-card"]'
PRICE = '[data-testid="plp_product-price"]'
VIEW_MORE = ".plp_product-list--view-more button"
VIEW_MORE_TEXT = re.compile(r"View [\d,]+ more", re.IGNORECASE)
FILL_TIMEOUT_MS = 3000
LOAD_TIMEOUT_MS = 10000
CLICK_TIMEOUT_MS = 8000
# A card that never fills (no price) is passed over; after this many the page is read as it is.
MAX_UNFILLED = 5

_AMOUNT_RE = re.compile(r"\$\d[\d,]*(?:\.\d+)?")

# Scrolls to the first card with no price that is not in `skip`, and returns its id.
_SHOW_EMPTY_CARD_JS = f"""skip => {{
    const card = Array.from(document.querySelectorAll('{CARD}'))
        .find(c => !skip.includes(c.id) && !c.querySelector('{PRICE}'));
    if (!card) return null;
    card.scrollIntoView({{block: "start"}});
    return card.id;
}}"""
_FILLED_JS = f"""id => !!document.getElementById(id)?.querySelector('{PRICE}')"""


class GapBrandScraper(CardScraper):
    """The parser the three brands share; it registers no store itself."""

    card_selectors = [CARD]
    name_selectors = ['[data-testid="plp_product-name"]']
    price_selectors = [PRICE]
    link_selectors = ['a[href*="product.do?"]']
    ready_selector = f"{CARD} {PRICE}"
    image_attrs = ("src",)  # srcset repeats the same photo at other widths

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the price before the discount in front of it when there is one."""
        price = card.select_one(PRICE)
        if price is None:
            return None
        labels = {}
        for element in price.select("[aria-label]"):
            kind, _, amounts = str(element["aria-label"]).partition(":")
            found = _AMOUNT_RE.search(amounts)
            if found:
                labels[kind.strip().lower()] = found.group()
        if "current price" in labels:
            before = labels.get("original price")
            return " ".join(p for p in (before, labels["current price"]) if p)
        found = _AMOUNT_RE.search(price.get_text(" ", strip=True))
        return found.group() if found else None

    def extract_link(self, card: Tag) -> str | None:
        """The product address with only the product id of its query."""
        link = super().extract_link(card)
        pid = parse_qs(urlsplit(link or "").query).get("pid")
        return f"{self.base_url}/browse/product.do?pid={pid[0]}" if pid else None

    def style_group_id(self, product: Product) -> str | None:
        """The product id without its colour digits."""
        pid = parse_qs(urlsplit(product.item_link or "").query).get("pid", [""])[0]
        if pid.isdigit() and len(pid) > 3:
            return f"{product.store}:{pid[:-3]}"
        return super().style_group_id(product)

    async def wait_until_settled(self, page: Page) -> None:
        """Scroll to each card that is still empty, so the site fills it."""
        unfilled: list[str] = []
        while len(unfilled) < MAX_UNFILLED:
            card_id = await page.evaluate(_SHOW_EMPTY_CARD_JS, unfilled)
            if card_id is None:
                return
            try:
                await page.wait_for_function(_FILLED_JS, arg=card_id, timeout=FILL_TIMEOUT_MS)
            except PlaywrightTimeoutError:
                unfilled.append(card_id)
        logger.warning("[%s] %d cards stayed empty", self.store_name, len(unfilled))

    async def load_more(self, page: Page, scroll_delay_seconds: float = 0.6) -> bool:
        """Click "View N more" and wait for the next cards.

        Returns False when there is no such button (the last cards are shown), it cannot be
        clicked or no card was added in time.
        """
        button = page.locator(VIEW_MORE).filter(has_text=VIEW_MORE_TEXT)
        if await button.count() == 0:
            return False
        before = await page.locator(CARD).count()
        try:
            await button.first.scroll_into_view_if_needed(timeout=CLICK_TIMEOUT_MS)
            await asyncio.sleep(scroll_delay_seconds)
            await button.first.click(timeout=CLICK_TIMEOUT_MS)
            await page.wait_for_function(
                "([card, n]) => document.querySelectorAll(card).length > n",
                arg=[CARD, before],
                timeout=LOAD_TIMEOUT_MS,
            )
        except PlaywrightError as exc:  # a timeout is one too
            logger.warning(
                '[%s] "View more" added no products (%s)', self.store_name, type(exc).__name__
            )
            return False
        return True


class GapScraper(GapBrandScraper):
    STORE_NAME = "Gap"
    BASE_URL = "https://www.gap.com"


class OldNavyScraper(GapBrandScraper):
    STORE_NAME = "OldNavy"
    BASE_URL = "https://oldnavy.gap.com"


class BananaRepublicScraper(GapBrandScraper):
    STORE_NAME = "BananaRepublic"
    BASE_URL = "https://bananarepublic.gap.com"
