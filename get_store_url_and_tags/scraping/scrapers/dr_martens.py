"""Dr. Martens (drmartens.com) shoe listing scraper.

A category page shows 36 cards. Its "Next page" link holds the address of the next page
(`?page=2`), which robots.txt allows. A click on it asks a path under /api/, which robots.txt
forbids, so the parser opens the address and never clicks.

A card is one colour of a shoe. It also links to the other colours, which are not read.
Every listed page is a shoe page, but an address such as ".../kids/junior/" does not say so.
The parser adds the "Shoes" tag to every page it reads.
"""

import re
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from bs4.element import Tag

from ...utils.urls import abs_url
from ..card_scraper import CardScraper

STORE_NAME = "DrMartens"
# The first part of each class name is generated and can change between releases of the site.
# Product links outside the grid have no card of this shape.
CARD = 'div[class$="_inner"]:has(header):has([data-price-label="current"])'
# The photo and name link to the colour shown; the swatches in the header link to the others.
MAIN_LINK = '[class$="_imageWrapper"] > a[href*="/p/"]'
CURRENT_PRICE = '[data-price-label="current"]'
NEXT_PAGE = 'a[aria-label="Next page"]'
# The image server is asked for this width instead of the 2048 pixels in `src`.
_WIDTH_RE = re.compile(r"\?w=2048&")


def _page(url: str) -> int:
    value = parse_qs(urlsplit(url).query).get("page", ["1"])[0]
    return int(value) if value.isdigit() else 1


class DrMartensScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.drmartens.com"

    card_selectors = [CARD]
    link_selectors = [MAIN_LINK]
    ready_selector = CARD

    async def scrape(self, page, url: str, tags: list[str], *args, **kwargs):
        if "Shoes" not in tags:
            tags = [*tags, "Shoes"]
        return await super().scrape(page, url, tags, *args, **kwargs)

    def extract_name(self, card: Tag) -> str | None:
        """The model and the kind of shoe, for example "1460 Smooth Leather Lace Up Boots"."""
        title = card.select_one('[class$="_title"]')
        if title is None:
            return None
        return " ".join(title.get_text(" ", strip=True).split()) or None

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the original price in front of it on a marked-down card."""
        current = card.select_one(CURRENT_PRICE)
        if current is None or not current.get_text(strip=True):
            return None
        original = card.select_one("header s")
        parts = (e.get_text(strip=True) for e in (original, current) if e is not None)
        return " ".join(p for p in parts if p)

    def extract_images(self, card: Tag) -> list[str]:
        """The shown colour's photos at 1080 pixels, a width the site's own `srcset` offers."""
        photos = (str(img.get("src") or "") for img in card.select('[class$="_imageWrapper"] img'))
        return list(
            dict.fromkeys(
                _WIDTH_RE.sub("?w=1080&", p) for p in photos if p.startswith("https://")
            )
        )

    def next_page_url(self, soup: BeautifulSoup, current_url: str) -> str | None:
        """The "Next page" link, when it is a later page of this same category."""
        link = soup.select_one(NEXT_PAGE)
        url = abs_url(str(link.get("href") or ""), current_url) if link else None
        if not url:
            return None
        here, there = urlsplit(current_url), urlsplit(url)
        same_category = (there.scheme, there.netloc, there.path) == (
            here.scheme,
            here.netloc,
            here.path,
        )
        if not same_category or set(parse_qs(there.query)) != {"page"}:
            return None
        return url if _page(url) > _page(current_url) else None
