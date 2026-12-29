"""Kendra Scott (kendrascott.com) product listing scraper.

A category page shows 24 cards and a "View More" button that adds the next 24 to the same grid,
so paging is done by `load_more`. The button calls `/api/bloomreach-caching/`, a path that
robots.txt allows by name. Each card is one style, shown in one of its colors.

Most page addresses name no gender. The store sells to women except on its men's pages, so the
tag is added here. Everything it sells is an accessory, jewelry included.
"""

from urllib.parse import quote, urlsplit, urlunsplit

from bs4.element import Tag
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from ...models import Product
from ...tagging import TagNormalizer
from ..card_scraper import CardScraper

STORE_NAME = "KendraScott"
GRID_CARD = '.product-grid [data-testid^="sf-product-tile"]'
VIEW_MORE = '[data-testid="sf-infinite-scroll"] button'
LOAD_TIMEOUT_MS = 15000
_GENDERS = ("Mens", "Womens", "Kids")
# Holds once more than n cards are drawn and each of them has its price.
_MORE_CARDS_JS = """([card, n]) => {
    const cards = [...document.querySelectorAll(card)];
    return cards.length > n && cards.every((c) => c.querySelector(".current-price"));
}"""


def _product_tags(page_url: str, page_tags: list[str]) -> list[str]:
    """The page's tags with one gender, taken from its address, and the type "Accessories"."""
    gender = "Mens" if "/fine-jewelry/mens-" in urlsplit(page_url).path else "Womens"
    rest = [t for t in page_tags if t not in _GENDERS and t != "Accessories"]
    return TagNormalizer().normalize([gender, *rest, "Accessories"])


class KendraScottScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.kendrascott.com"

    card_selectors = [GRID_CARD]
    name_selectors = [".product-name"]
    link_selectors = ["a.product-title"]
    ready_selector = GRID_CARD
    image_attrs = ("src",)  # srcset repeats the same photo at many widths
    # Product photos only, not the badge and heart icons.
    image_keep = staticmethod(lambda url: "/Catalogs/" in url)  # type: ignore[assignment]

    async def scrape(self, page, url: str, tags: list[str], *args, **kwargs):
        return await super().scrape(page, url, _product_tags(url, tags), *args, **kwargs)

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the price before the discount in front of it when there is one."""
        current = card.select_one(".current-price[data-value]")
        if current is None:
            return None
        price = f"${current['data-value']}"
        was = card.select_one("s.list-price")
        if current.get("data-is-sale") != "true" or was is None:
            return price
        return f"{was.get_text(strip=True)} {price}"

    def extract_link(self, card: Tag) -> str | None:
        """The product URL without a query. Some paths hold a no-break space, which is encoded."""
        link = super().extract_link(card)
        if not link:
            return None
        parts = urlsplit(link)
        return urlunsplit(parts._replace(path=quote(parts.path, safe="/%"), query="", fragment=""))

    def parse_html(self, soup, tags: list[str]) -> list[Product]:
        products = super().parse_html(soup, tags)
        for product in products:
            if product.original_price_amount is not None and "Sale" not in product.tags:
                product.tags = [*product.tags, "Sale"]
        return products

    async def load_more(self, page, scroll_delay_seconds: float = 0.6) -> bool:
        """Click "View More" and wait for the next cards with their prices.

        Returns False when there is no button (the last page) or no card was added in time. A
        card that never gets a price does not end the list: it is dropped and counted later.
        The click is sent to the button itself, so a sign-up pop-up over it does not get it.
        """
        button = page.locator(VIEW_MORE)
        if await button.count() == 0:
            return False
        before = await page.locator(GRID_CARD).count()
        await button.first.dispatch_event("click")
        try:
            await page.wait_for_function(
                _MORE_CARDS_JS, arg=[GRID_CARD, before], timeout=LOAD_TIMEOUT_MS
            )
        except PlaywrightTimeoutError:
            return await page.locator(GRID_CARD).count() > before
        return True
