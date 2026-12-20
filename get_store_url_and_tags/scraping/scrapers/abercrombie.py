"""Abercrombie product listing scraper."""

from bs4 import BeautifulSoup

from ..base import BaseScraper
from ..card_descriptions import collect_item_descriptions_from_card
from ..parsing import class_contains, collect_image_urls, first_match, parse_price
from ..product import Product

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


class AbercrombieScraper(BaseScraper):
    def __init__(self):
        super().__init__(STORE_NAME)
        self.base_url = "https://www.abercrombie.com"

    def content_ready_selector(self) -> str | None:
        """Catalog is JS-rendered; wait for product cards to appear (testid or class)."""
        return '[data-testid="catalog-product-card"], li[class*="productCard-module__productCard"]'

    def parse_html(self, soup: BeautifulSoup, tags: list[str]) -> list[Product]:
        products = []
        # Prefer stable data-testid; fall back to li with productCard class (handles prefixed classes)
        cards = soup.find_all(attrs={"data-testid": "catalog-product-card"})
        if not cards:
            cards = soup.find_all(
                "li", class_=lambda c: class_contains(c, "productCard-module__productCard")
            )

        for card in cards:
            name = None
            # Prefer data-testid (stable); then h2; then class product-name
            name_el = first_match(
                card, ['[data-testid="catalog-product-card-name"]', "h2"]
            ) or card.find(class_=lambda c: class_contains(c, "product-name"))
            if name_el:
                name = name_el.get_text(strip=True)
            # Reject accessibility/screen-reader placeholder text from any source
            if name and "Activating this element" in name:
                name = None
            if not name:
                el = card.find(
                    lambda tag: tag.has_attr("data-cmp") and tag.get("data-cmp") == "productName"
                )
                if el:
                    name = _product_name_only(el.get_text())
            # Fallback: use the product link's text (one get_text instead of iterating all <a>).
            if not name:
                _link = card.find(
                    "a", class_=lambda c: class_contains(c, "link", case_sensitive=False)
                ) or card.find("a")
                if _link:
                    _raw = _product_name_only(_link.get_text())
                    if _raw and len(_raw) > 3:
                        name = _raw
            if not name:
                name = None
            if name:
                name = name.replace("New!", "")

            price_elem = first_match(card, ['[data-testid="product-price"]'])
            if not price_elem:
                price_elem = card.find(
                    "span",
                    class_=lambda c: (
                        class_contains(c, "price", case_sensitive=False)
                        and not class_contains(c, "original")
                        and not class_contains(c, "discount")
                    ),
                )
            if not price_elem:
                price_elem = card.find(
                    lambda tag: (
                        tag.has_attr("data-cmp") and "price" in (tag.get("data-cmp") or "").lower()
                    )
                )

            link_elem = card.find(
                "a", class_=lambda c: class_contains(c, "link", case_sensitive=False)
            )
            if not link_elem:
                link_elem = card.find("a")

            price = price_elem.text.strip() if price_elem else None
            if price and "$" in price and len(price) > 3:
                parts = price.split("$")
                if len(parts) > 2 and parts[1] == parts[2]:
                    price = f"${parts[1]}"

            link = link_elem["href"] if link_elem and link_elem.has_attr("href") else None
            # Placeholder data: URIs are dropped; store rules (swatches, thumbnails) via `keep`.
            item_image_links = collect_image_urls(
                card,
                self.base_url,
                attrs=("src",),
                keep=_is_usable_abercrombie_cdn_image,
            )

            # Some pages render only a 1x1 placeholder in <img src="..."> and
            # rely on JS to resolve real imagery. In that case, use the card's
            # data-intlkic to reconstruct a deterministic image URL.
            if not item_image_links:
                intlkic = card.get("data-intlkic")
                if intlkic:
                    fallback = _image_url_from_intlkic(intlkic)
                    if fallback:
                        item_image_links = [fallback]

            if link and link.startswith("/"):
                link = self.base_url + link

            if name:
                parsed = parse_price(price)
                item_descriptions = collect_item_descriptions_from_card(card, name)
                products.append(
                    Product(
                        store=self.store_name,
                        item_name=name,
                        item_image_links=item_image_links,
                        item_link=link,
                        price=price,
                        price_amount=parsed.current,
                        original_price_amount=parsed.original,
                        currency=parsed.currency,
                        tags=tags,
                        item_descriptions=item_descriptions,
                    )
                )
        return products
