"""The check every scraped link passes before it can be saved."""

from collections.abc import Iterable

from ..models import Product
from ..utils.logger import get_logger
from ..utils.urls import is_https_url, same_site

logger = get_logger(__name__)

SHOWN_IN_LOG = 3


class LinkCheck:
    """One store's check. It remembers what it refused, so a link met twice counts once.

    `domains` are the store's own domains. None means they are not known here, and only
    https is required of a product link.
    """

    def __init__(self, store_name: str, domains: Iterable[str] | None):
        self.store_name = store_name
        self.domains = None if domains is None else tuple(domains)
        self.refused_products: set[str] = set()
        self.refused_photos: set[str] = set()

    def _own_link(self, link: str) -> bool:
        if not is_https_url(link):
            return False
        return self.domains is None or any(same_site(link, d) for d in self.domains)

    def _photo_ok(self, url: object) -> bool:
        if is_https_url(url):
            return True
        self._note(self.refused_photos, str(url), "photo")
        return False

    def _note(self, seen: set[str], url: str, kind: str) -> None:
        if url not in seen and len(seen) < SHOWN_IN_LOG:
            logger.warning("[%s] Refused %s link %r", self.store_name, kind, url[:200])
        seen.add(url)

    def apply(self, products: list[Product]) -> list[Product]:
        """The products that may be saved, with their refused photos removed (in place).

        A product without a link is kept: storage reports it and does not save it."""
        kept: list[Product] = []
        for product in products:
            link = product.item_link
            if link and not self._own_link(link):
                self._note(self.refused_products, link, "product")
                continue
            product.item_image_links = [u for u in product.item_image_links if self._photo_ok(u)]
            product.product_images = [
                i for i in product.product_images if self._photo_ok(i.get("url"))
            ]
            kept.append(product)
        return kept
