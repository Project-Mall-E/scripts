"""Abercrombie product listing scraper."""

import re
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from ..card_descriptions import collect_item_descriptions_from_card
from ..card_scraper import CardScraper
from ..parsing import class_contains

STORE_NAME = "Abercrombie"


def _is_usable_abercrombie_cdn_image(url: str) -> bool:
    """
    Omit Scene7 URLs that are not meaningful product photography on a listing card:
    policy=product-xsmall thumbnails and *_sw swatch variants.
    """
    if "img.abercrombie.com/is/image/anf/" not in url:
        return True
    if "policy=product-xsmall" in url.lower():
        return False
    path = url.split("?", 1)[0]
    asset = path.rsplit("/", 1)[-1]
    if asset.endswith("_sw"):
        return False
    return True


def _image_url_from_intlkic(intlkic: str) -> str | None:
    """
    Build an Abercrombie image URL from the product card's data-intlkic id.
    Example intlkic: "KIC_116-6054-00163-380".
    """
    if not intlkic:
        return None
    kic = intlkic.strip()
    # On Abercrombie listing pages, when the visible <img> only contains a
    # 1x1 placeholder, the real image is typically served under the `_prod1`
    # variant (not `_model1`). Prefer `_prod1` for that fallback.
    #
    # If the id already includes a suffix, keep it as-is.
    if "_prod" in kic or "_model" in kic:
        image_id = kic
    else:
        image_id = f"{kic}_prod1"
    return f"https://img.abercrombie.com/is/image/anf/{image_id}?policy=product-medium"


def visible_price(card) -> str | None:
    """The prices the card shows, joined with spaces ("$44.95 $33.71"), or None.

    The price element also holds a screen-reader sentence ("Was $44.95, now $33.71") that would
    repeat the numbers, and the visible part may hold a promo badge, which is not a price.
    A price shown twice ("$25" and "$25") is given once. Hollister shares this markup.
    """
    wrapper = card.select_one('[data-testid="product-price-text-wrapper"]')
    if wrapper is None:
        return None
    spans = wrapper.select(".product-price-text") or wrapper.find_all("span")
    parts = [text for text in (s.get_text(strip=True) for s in spans) if text]
    if len(set(parts)) == 1:
        return parts[0]
    return " ".join(parts) or None


def colour_link(link: str | None) -> str | None:
    """The product URL with only `seq` kept. Every colour of a style has the same path;
    `seq` is the colour's position and the only query value that tells two cards apart. The
    rest (categoryId, gridProductPosition ...) is tracking that changes between category pages
    and would save one product many times. Without `seq`, the link has no query.
    Shared by the stores on this platform.
    """
    if not link:
        return None
    parts = urlsplit(link)
    seq = parse_qs(parts.query).get("seq", [None])[0]
    query = urlencode({"seq": seq}) if seq else ""
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


def _product_name_only(raw: str) -> str:
    """Extract product name by dropping price/promo text (e.g. $14.95, Price After 25% Off)."""
    if not raw or "Activating this element" in raw:
        return ""
    first_line = raw.split("\n")[0].strip()
    # Card link text is often "name$14.95$11.21Price After 25% Off..."; keep only the name.
    for sep in ("$", "Price ", "price "):
        idx = first_line.find(sep)
        if idx != -1:
            first_line = first_line[:idx]
    return first_line.strip()


GALLERY_IMAGE_BASE = "https://img.abercrombie.com/is/image/anf/"
GALLERY_POLICY = "product-large"
_GALLERY_ID_RE = re.compile(r"/is/image/anf/(KIC_[^/?#]+?_([a-z]+\d+))(?:[?#]|$)")


def gallery_from_page(soup) -> list[dict]:
    """Gallery photos in the page's image section, in page order, one per image id.

    The section also holds the zoom layer and may repeat an id at another size, so images are
    deduped by id. Swatches (`_sw`) are not in the pattern, so they are never taken. Each
    image is rebuilt at the large size: the page serves a medium one.
    """
    section = soup.select_one('[data-testid="product-image-section"]')
    if section is None:
        return []
    images: list[dict] = []
    seen: set[str] = set()
    for img in section.find_all("img"):
        match = _GALLERY_ID_RE.search(img.get("src") or "")
        if not match or match.group(1) in seen:
            continue
        seen.add(match.group(1))
        images.append(
            {
                "url": f"{GALLERY_IMAGE_BASE}{match.group(1)}?policy={GALLERY_POLICY}",
                "view": match.group(2),
                "width": None,
                "position": len(images) + 1,
            }
        )
    return images


NEXT_BUTTON = "button[aria-label='Go to next page']"


async def click_next_page(page, next_button: str) -> bool:
    """Click the grid's next-page button and wait until the first card changes.

    The click swaps the grid for the next 90 products. Returns False when there is no enabled
    button, or the grid did not change within 15 seconds. Shared by the stores on this platform.
    """
    button = page.locator(next_button).first
    if await button.count() == 0 or await button.is_disabled():
        return False
    first_card = page.locator("[data-intlkic]").first
    before = await first_card.get_attribute("data-intlkic")
    await button.scroll_into_view_if_needed()
    await button.click()
    try:
        await page.wait_for_function(
            "(b) => { const c = document.querySelector('[data-intlkic]');"
            " return c && c.dataset.intlkic !== b; }",
            arg=before,
            timeout=15000,
        )
    except PlaywrightTimeoutError:
        return False
    return True


class AbercrombieScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.abercrombie.com"

    # Catalog is JS-rendered. Prefer stable data-testid; fall back to prefixed module classes.
    card_selectors = [
        '[data-testid="catalog-product-card"]',
        'li[class*="productCard-module__productCard"]',
    ]
    ready_selector = ", ".join(card_selectors)
    name_selectors = ['[data-testid="catalog-product-card-name"]', "h2", '[class*="product-name"]']
    price_selectors = ['[data-testid="product-price"]']
    link_selectors = ['a[class*="link" i]', "a"]
    image_keep = staticmethod(_is_usable_abercrombie_cdn_image)

    def extract_name(self, card):
        name = super().extract_name(card)
        # Reject accessibility/screen-reader placeholder text from any source
        if name and "Activating this element" in name:
            name = None
        if not name:
            el = card.find(lambda tag: tag.get("data-cmp") == "productName")
            if el:
                name = _product_name_only(el.get_text())
        # Fallback: the product link's text.
        if not name:
            link = card.select_one('a[class*="link" i]') or card.find("a")
            if link:
                raw = _product_name_only(link.get_text())
                if raw and len(raw) > 3:
                    name = raw
        return name.replace("New!", "") if name else None

    def extract_price(self, card):
        visible = visible_price(card)
        if visible:
            return visible
        price = super().extract_price(card)
        if not price:
            elem = card.find(
                "span",
                class_=lambda c: (
                    class_contains(c, "price", case_sensitive=False)
                    and not class_contains(c, "original")
                    and not class_contains(c, "discount")
                ),
            ) or card.find(lambda tag: "price" in (tag.get("data-cmp") or "").lower())
            price = elem.text.strip() if elem else None
        if price and "$" in price and len(price) > 3:
            parts = price.split("$")
            if len(parts) > 2 and parts[1] == parts[2]:
                price = f"${parts[1]}"
        return price

    def extract_link(self, card):
        return colour_link(super().extract_link(card))

    def extract_images(self, card):
        images = super().extract_images(card)
        # Some pages render only a 1x1 placeholder in <img src>; rebuild the URL from the id.
        if not images:
            intlkic = card.get("data-intlkic")
            fallback = _image_url_from_intlkic(intlkic) if intlkic else None
            if fallback:
                images = [fallback]
        return images

    def extract_descriptions(self, card, name):
        return collect_item_descriptions_from_card(card, name)

    def gallery_images(self, soup):
        return gallery_from_page(soup)

    async def load_more(self, page, scroll_delay_seconds: float = 0.6) -> bool:
        """Click "Go to next page". Opening the next page's URL directly gets Abercrombie's
        "Client Challenge" page, so the page is changed from inside the session."""
        return await click_next_page(page, NEXT_BUTTON)
