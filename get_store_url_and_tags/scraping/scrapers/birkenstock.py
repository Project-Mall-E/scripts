"""Birkenstock (birkenstock.com) product listing scraper.

A category page holds 24 cards. Its "Load more" button asks a path that robots.txt forbids, but
it also carries the address of the next page (`?start=24&sz=24`), which robots.txt allows, so the
parser opens that address and never clicks.

A card holds a price block for each colour; only the block of the colour shown lacks `inert`.
A colour or material of a model has its own card and its own link.

Every listed page is a shoe page, but an address such as ".../back-strap/" does not say so. The
parser adds the "Shoes" tag to every page it reads.
"""

import base64
import binascii
import re
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from bs4.element import Tag

from ...utils.urls import abs_url
from ..card_scraper import CardScraper

STORE_NAME = "Birkenstock"
# Promotion tiles are `section.b-product_tile`.
CARD = "div.b-product_tile[data-pid]"
PRICE_BLOCK = '[data-tau="product_price"] .b-price:not([inert])'
# The page after this one. The button for the page before sits in `.m-previous`.
NEXT_PAGE = ".b-load_more:not(.m-previous) [data-history-url]"
_IMAGE_SIZE_RE = re.compile(r"sw=490&sh=490")


def _start(url: str) -> int:
    value = parse_qs(urlsplit(url).query).get("start", ["0"])[0]
    return int(value) if value.isdigit() else 0


class BirkenstockScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.birkenstock.com"

    card_selectors = [CARD]
    link_selectors = ['a[href$=".html"]']
    ready_selector = f"{CARD} {PRICE_BLOCK}"

    async def scrape(self, page, url: str, tags: list[str], *args, **kwargs):
        if "Shoes" not in tags:
            tags = [*tags, "Shoes"]
        return await super().scrape(page, url, tags, *args, **kwargs)

    def extract_name(self, card: Tag) -> str | None:
        """The model, followed by the material and colour."""
        model = card.select_one("h3.b-product_tile-title")
        if model is None:
            return None
        parts = [model, card.select_one(".b-product_tile-aux_name")]
        texts = (" ".join(e.get_text(" ", strip=True).split()) for e in parts if e is not None)
        return " ".join(t for t in texts if t) or None

    def extract_price(self, card: Tag) -> str | None:
        """The shown colour's price, with the old price in front of it on a marked-down card."""
        block = card.select_one(PRICE_BLOCK)
        if block is None:
            return None
        texts = (
            str(text).strip()
            for item in block.select(".b-price-item")
            for text in item.find_all(string=True)
            if text.find_parent(class_="b-sr_only") is None  # "Price:", for screen readers
        )
        return " ".join(t for t in texts if t) or None

    def extract_images(self, card: Tag) -> list[str]:
        """The shown colour's photos at 980 pixels, a size the site's own `srcset` offers.

        `src` holds a placeholder until the photo is on the screen, so `data-src` is read.
        """
        track = card.select_one(".b-product_slider-track")
        if track is None:
            return []
        photos = (str(img.get("data-src") or "") for img in track.select("img"))
        return list(
            dict.fromkeys(
                _IMAGE_SIZE_RE.sub("sw=980&sh=980", p) for p in photos if p.startswith("https://")
            )
        )

    def next_page_url(self, soup: BeautifulSoup, current_url: str) -> str | None:
        """The address the "Load more" button holds, or None on the last page.

        Only a later page of the same category is taken.
        """
        button = soup.select_one(NEXT_PAGE)
        if button is None:
            return None
        try:
            encoded = str(button["data-history-url"])
            link = base64.b64decode(encoded, validate=True).decode()
        except (binascii.Error, UnicodeDecodeError):
            return None
        next_url = abs_url(link, self.base_url)
        if not next_url:
            return None
        new, old = urlsplit(next_url), urlsplit(current_url)
        if (new.scheme, new.netloc, new.path) != (old.scheme, old.netloc, old.path):
            return None
        if set(parse_qs(new.query)) - {"start", "sz"} or _start(next_url) <= _start(current_url):
            return None
        return next_url
