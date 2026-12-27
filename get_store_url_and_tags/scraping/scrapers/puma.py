"""Puma product listing scraper.

A category page shows 24 cards and adds the next ones when the last card is scrolled into view
(the page asks `/api/graphql` for them, which robots.txt allows). Each scroll counts as one page
of `max_pages`. A card can lack its link until it has been on the screen, so such a card is
scrolled to before the page is read.

Colours: Puma shows each colour of a style as its own card, told apart only by the `swatch` query
of its link. The query is left out of the link, so one style is one product: the colour shown
first gives the price and the photo.
"""

import asyncio
from urllib.parse import urlsplit

from bs4.element import Tag
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from ...utils.logger import get_logger
from ..card_scraper import CardScraper

logger = get_logger(__name__)

CARD = 'li[data-test-id="product-list-item"]'
LINK = 'a[data-test-id="product-list-item-link"]'
PRICE = '[data-test-id="price"]'
SALE_PRICE = '[data-test-id="sale-price"]'
FILL_TIMEOUT_MS = 3000
LOAD_TIMEOUT_MS = 10000
# A card that never gets its link is passed over; after this many the page is read as it is.
MAX_UNFILLED = 5

# Scrolls to the first card with no link whose position is not in `skip`, and returns its position.
_SHOW_EMPTY_CARD_JS = f"""skip => {{
    const cards = Array.from(document.querySelectorAll('{CARD}'));
    const i = cards.findIndex((c, n) => !skip.includes(n) && !c.querySelector('{LINK}[href]'));
    if (i < 0) return null;
    cards[i].scrollIntoView({{block: "center"}});
    return i;
}}"""
_FILLED_JS = f"""i => !!document.querySelectorAll('{CARD}')[i]?.querySelector('{LINK}[href]')"""
# Up first: a browser already at the last card would not see a second scroll to it.
_SHOW_LAST_CARD_JS = f"""() => {{
    window.scrollTo(0, 0);
    requestAnimationFrame(() => {{
        const cards = document.querySelectorAll('{CARD}');
        cards[cards.length - 1]?.scrollIntoView({{block: "center"}});
    }});
}}"""


class PumaScraper(CardScraper):
    STORE_NAME = "Puma"
    BASE_URL = "https://us.puma.com"

    card_selectors = [CARD]
    link_selectors = [LINK]
    ready_selector = f"{CARD} {PRICE}, {CARD} {SALE_PRICE}"

    def extract_name(self, card: Tag) -> str | None:
        """The model line and the kind of shoe, without the colour between them."""
        model, kind = card.select_one("h2"), card.select_one("h3")
        if model is None:
            return None
        parts = [e.get_text(" ", strip=True) for e in (model, kind) if e is not None]
        return " ".join(p for p in parts if p) or None

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the crossed-out price in front of it on a marked-down card."""
        sale = card.select_one(SALE_PRICE)
        if sale is None:
            price = card.select_one(PRICE)
            return price.get_text(strip=True) or None if price else None
        current = sale.get_text(strip=True)
        if not current:
            return None
        before = card.select_one(".line-through")
        parts = (before.get_text(strip=True) if before else "", current)
        return " ".join(p for p in parts if p)

    def extract_link(self, card: Tag) -> str | None:
        """The product address without its query, which only picks the colour."""
        link = super().extract_link(card)
        return urlsplit(link)._replace(query="", fragment="").geturl() if link else None

    def extract_images(self, card: Tag) -> list[str]:
        """The card's photos at 600 pixels, a width the site's own `srcset` offers.

        `srcset` is not read: these image addresses hold commas.
        """
        photos = (str(img.get("src") or "") for img in card.select("img"))
        return list(
            dict.fromkeys(
                p.replace(",w_300,h_300/", ",w_600,h_600/")
                for p in photos
                if p.startswith("https://")
            )
        )

    async def wait_until_settled(self, page: Page) -> None:
        """Scroll to each card that still has no link, so the site fills it."""
        unfilled: list[int] = []
        while len(unfilled) < MAX_UNFILLED:
            position = await page.evaluate(_SHOW_EMPTY_CARD_JS, unfilled)
            if position is None:
                return
            try:
                await page.wait_for_function(_FILLED_JS, arg=position, timeout=FILL_TIMEOUT_MS)
            except PlaywrightTimeoutError:
                unfilled.append(position)
        logger.warning("[%s] %d cards got no link", self.store_name, len(unfilled))

    async def load_more(self, page: Page, scroll_delay_seconds: float = 0.6) -> bool:
        """Scroll to the last card and wait for the next ones.

        Returns False when no card is added in time, which is how the end of the list looks.
        """
        before = await page.locator(CARD).count()
        if before == 0:
            return False
        try:
            await page.evaluate(_SHOW_LAST_CARD_JS)
            await asyncio.sleep(scroll_delay_seconds)
            await page.wait_for_function(
                "([card, n]) => document.querySelectorAll(card).length > n",
                arg=[CARD, before],
                timeout=LOAD_TIMEOUT_MS,
            )
        except PlaywrightTimeoutError:
            return False
        except PlaywrightError as exc:
            logger.warning(
                "[%s] Could not scroll for more (%s)", self.store_name, type(exc).__name__
            )
            return False
        return True
