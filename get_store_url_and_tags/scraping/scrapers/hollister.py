"""Hollister product listing scraper.

Hollister runs on the same storefront platform as Abercrombie (same parent company), so the
grid has the same shape: `catalog-product-card` cards, 90 per page, a "Go to next page" button.
Opening the next page's URL directly can get a "Client Challenge" page, so the page is changed
from inside the session by clicking the button (see `load_more`).
"""

from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from ..card_descriptions import collect_item_descriptions_from_card
from ..card_scraper import CardScraper
from .abercrombie import NEXT_BUTTON, click_next_page

STORE_NAME = "Hollister"
IMAGE_HOST = "https://img.hollisterco.com/is/image/anf/"


def _is_product_photo(url: str) -> bool:
    """Drop swatch chips (`*_sw`, policy=product-xsmall); they are not product photos."""
    if "policy=product-xsmall" in url.lower():
        return False
    return not url.split("?", 1)[0].endswith("_sw")


class HollisterScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.hollisterco.com"

    card_selectors = ['[data-testid="catalog-product-card"]']
    ready_selector = ", ".join(card_selectors)
    name_selectors = ['[data-testid="catalog-product-card-name"]', "h2"]
    price_selectors = ['[data-testid="product-price"]']
    link_selectors = [
        '[data-testid="product-card-link"]',
        '[data-testid="catalog-product-card-image-link"]',
    ]
    image_keep = staticmethod(_is_product_photo)  # type: ignore[assignment]

    def extract_price(self, card):
        """Join the visible price parts with spaces ("$44.95 $33.71"). The element also holds a
        screen-reader sentence ("Was $44.95, now $33.71") that would repeat the numbers."""
        element = card.select_one('[data-testid="product-price-text-wrapper"]')
        if element is None:
            return super().extract_price(card)
        parts = [p.get_text(strip=True) for p in element.find_all("span")]
        return " ".join(p for p in parts if p) or None

    def extract_link(self, card):
        """The product URL with only `seq` kept. Every colour in the grid has the same path;
        `seq` is the colour's position and the only query value that tells two cards apart. The
        rest (categoryId, gridProductPosition ...) is tracking that changes between loads and
        would save one product many times. Without `seq`, the link has no query."""
        link = super().extract_link(card)
        if not link:
            return None
        parts = urlsplit(link)
        seq = parse_qs(parts.query).get("seq", [None])[0]
        query = urlencode({"seq": seq}) if seq else ""
        return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))

    def extract_images(self, card):
        images = super().extract_images(card)
        # Cards below the fold show a 1x1 placeholder until scrolled; rebuild the first photo
        # from the card's image id.
        kic = (card.get("data-intlkic") or "").strip()
        if not images and kic:
            suffix = "" if "_prod" in kic or "_model" in kic else "_prod1"
            images = [f"{IMAGE_HOST}{kic}{suffix}?policy=product-medium"]
        return images

    def extract_descriptions(self, card, name):
        return collect_item_descriptions_from_card(card, name)

    async def load_more(self, page, scroll_delay_seconds: float = 0.6) -> bool:
        return await click_next_page(page, NEXT_BUTTON)
