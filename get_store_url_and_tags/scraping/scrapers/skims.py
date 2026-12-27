"""SKIMS (skims.com) product listing scraper.

A category page holds its first 24 products in a grid, and nothing else can be read from it: the
"View More" link and the request it makes carry `cursor=` and `direction=`, which robots.txt
forbids. Larger categories are covered by also listing the site's narrower pages (the bra styles,
for example). The page also shows carousels of recommended products from other categories, so only
the cards of the grid are read.

Most page addresses name no gender. A page is for men or children only when its address says so,
so every other page is tagged "Womens". A few addresses name the wrong clothing type ("boy-shorts"
is underwear) and are corrected here.
"""

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from bs4.element import Tag

from ..card_scraper import CardScraper

STORE_NAME = "Skims"
GRID_CARD = 'div.grid-flow-row > div[data-testid="product-card"]'
GENDER_TAGS = frozenset({"Womens", "Mens", "Kids", "Unisex"})

# Pages whose address gives a wrong clothing type.
PAGE_TYPES = {
    "bikini-underwear": "Underwear",
    "boy-shorts": "Underwear",
    "t-shirt-bras": "Underwear",
}
IMAGE_WIDTH = "1080"


def _phone_size(url: str) -> str:
    """The whole photo at a width that suits a phone screen (the card asks for a cropped one)."""
    parts = urlsplit(url)
    query = {k: v for k, v in parse_qsl(parts.query) if k in ("v", "auto")}
    return urlunsplit(parts._replace(query=urlencode(query | {"w": IMAGE_WIDTH})))


class SkimsScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://skims.com"

    card_selectors = [GRID_CARD]
    link_selectors = ['a[href*="/products/"]']
    ready_selector = GRID_CARD
    image_attrs = ("src",)  # srcset repeats the same photo at many widths

    async def scrape(self, page, url: str, tags: list[str], *args, **kwargs):
        slug = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
        if slug in PAGE_TYPES:
            tags = [t for t in tags if t in GENDER_TAGS] + [PAGE_TYPES[slug]]
        if not GENDER_TAGS.intersection(tags):
            tags = ["Womens", *tags]
        return await super().scrape(page, url, tags, *args, **kwargs)

    def extract_name(self, card: Tag) -> str | None:
        """The product line and the title, for example "SKIMS ULTIMATE balconette push-up bra"."""
        title = card.select_one("h3")
        if title is None or not title.get_text(strip=True):
            return None
        line = title.parent.find("p") if title.parent else None
        return " ".join(e.get_text(" ", strip=True) for e in (line, title) if e).strip()

    def extract_price(self, card: Tag) -> str | None:
        """The current price, with the struck-out price in front of it when there is one."""
        row = card.select_one('[data-testid="product-card-price-row"]')
        return (row.get_text(" ", strip=True) or None) if row else None

    def extract_images(self, card: Tag) -> list[str]:
        photos = [img for img in card.select('img[data-testid="media-image"]') if img.get("src")]
        return list(dict.fromkeys(_phone_size(str(img["src"])) for img in photos))
