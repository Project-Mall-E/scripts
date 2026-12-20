"""Abercrombie product listing scraper."""

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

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


PAGE_SIZE = 90  # products per Abercrombie category page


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
    image_attrs = ("src",)
    image_keep = _is_usable_abercrombie_cdn_image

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

    def next_page_url(self, soup, current_url):
        """Abercrombie pages by the `start` offset in the query string, 90 products a page."""
        parts = urlsplit(current_url)
        query = dict(parse_qsl(parts.query))
        query["start"] = str(int(query.get("start", 0)) + PAGE_SIZE)
        query.setdefault("rows", str(PAGE_SIZE))
        return urlunsplit(parts._replace(query=urlencode(query)))
