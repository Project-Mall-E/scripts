"""Vuori (vuoriclothing.com) product listing scraper.

A category page shows 48 cards and a "Show More" button that adds the next 48 to the same grid,
so paging is done by `load_more`. Each card is one style, shown in one of its colours.

Two things get in the way of that button. The filter panels have hidden "Show More" buttons of
their own, so only the button next to the grid is clicked. A sign-up pop-up can open at any time
and cover it, so the pop-up is closed first.

Men's shorts, pants and some other pages have no gender in their address (`/collections/shorts`),
so their products are given the "Mens" tag here.
"""

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from bs4.element import Tag
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from ...utils.logger import get_logger
from ..card_scraper import CardScraper

logger = get_logger(__name__)

STORE_NAME = "Vuori"
GRID = '[data-testid="Plp-ConnectedProductRow"]'
GRID_CARD = f'{GRID} div[data-testid="productCard"]'
SHOW_MORE = f'{GRID} button:text-is("Show More")'
POPUP = '[role="dialog"][aria-label="POPUP Form"]'
POPUP_CLOSE = f'{POPUP} button[aria-label="Close dialog"]'
CLICK_TIMEOUT_MS = 5000
LOAD_TIMEOUT_MS = 15000

# Pages whose address does not say "mens" but which hold men's clothes only.
MENS_PAGES = frozenset(
    {
        "boardshorts",
        "joggers",
        "long-sleeve-tops",
        "pants",
        "polos-and-button-downs",
        "polos-henleys",
        "short-sleeve-tees",
        "shorts",
        "tanks",
    }
)

# A card's label ends in "$110. Press Enter ..." or "was $118, now $94. Press Enter ...".
_LABEL_PRICE_RE = re.compile(
    r"(?:was (?P<was>\$\d[\d,]*(?:\.\d+)?), now )?"
    r"(?P<price>\$\d[\d,]*(?:\.\d+)?)\. Press Enter"
)
IMAGE_SIZE = {"width": "1080", "height": "1350"}


def _phone_size(url: str) -> str:
    """The same photo at a width that suits a phone screen (the card asks for a thumbnail)."""
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query)) | IMAGE_SIZE
    return urlunsplit(parts._replace(query=urlencode(query)))


class VuoriScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://vuoriclothing.com"

    card_selectors = [GRID_CARD]
    link_selectors = ['a[href*="/products/"]']
    ready_selector = GRID_CARD
    image_attrs = ("src",)  # srcset repeats the same photo at many widths

    async def scrape(self, page, url: str, tags: list[str], *args, **kwargs):
        if urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1] in MENS_PAGES and "Mens" not in tags:
            tags = ["Mens", *tags]
        return await super().scrape(page, url, tags, *args, **kwargs)

    def extract_name(self, card: Tag) -> str | None:
        image = card.select_one("img[data-product-name]")
        name = image.get("data-product-name") if image else None
        return (name.strip() or None) if isinstance(name, str) else None

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the price before the discount in front of it when there is one."""
        link = card.select_one("a[aria-label]")
        found = _LABEL_PRICE_RE.search(str(link["aria-label"])) if link else None
        if not found:
            return None
        return " ".join(p for p in (found["was"], found["price"]) if p)

    def extract_images(self, card: Tag) -> list[str]:
        return [_phone_size(url) for url in super().extract_images(card)]

    def extract_link(self, card: Tag) -> str | None:
        """The product URL without its search and collection query."""
        link = super().extract_link(card)
        return urlunsplit(urlsplit(link)._replace(query="", fragment="")) if link else None

    async def load_more(self, page, scroll_delay_seconds: float = 0.6) -> bool:
        """Click "Show More" and wait for the next cards.

        Returns False when there is no button (the last page), the button cannot be clicked or
        no card was added in time.
        """
        button = page.locator(SHOW_MORE)
        if await button.count() == 0:
            return False
        before = await page.locator(GRID_CARD).count()
        for _attempt in range(2):  # the pop-up can open between closing it and the click
            await self._close_popup(page)
            try:
                await button.first.click(timeout=CLICK_TIMEOUT_MS)
                break
            except PlaywrightTimeoutError:
                continue
        else:
            logger.warning('[%s] Could not click "Show More"', STORE_NAME)
            return False
        try:
            await page.wait_for_function(
                "([card, n]) => document.querySelectorAll(card).length > n",
                arg=[GRID_CARD, before],
                timeout=LOAD_TIMEOUT_MS,
            )
        except PlaywrightTimeoutError:
            return False
        return True

    async def _close_popup(self, page) -> None:
        close = page.locator(POPUP_CLOSE).first
        if await close.count() == 0 or not await close.is_visible():
            return
        try:
            await close.click(timeout=CLICK_TIMEOUT_MS)
        except PlaywrightTimeoutError:
            logger.warning("[%s] Could not close the sign-up pop-up", STORE_NAME)
