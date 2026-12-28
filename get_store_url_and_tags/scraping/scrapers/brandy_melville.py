"""Brandy Melville (Shopify, theme with infinite scroll) product listing scraper.

A category page is a grid of `li.grid__item` cards. The first 20 products are in the HTML; the
rest load when the `.load-more` marker scrolls into view (`<collection-infinite-scroll>`), so paging is
done by `load_more`, not by URL.
"""

import asyncio

from ..card_scraper import CardScraper

STORE_NAME = "BrandyMelville"


class BrandyMelvilleScraper(CardScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://us.brandymelville.com"
    shopify_size_feed = True

    card_selectors = ["li.grid__item"]
    name_selectors = [".card-information__text"]
    # The sale price comes first: it is the price to pay. The regular price is the fallback.
    price_selectors = [".price-item--sale:not(:empty)", ".price-item--regular:not(:empty)"]
    link_selectors = ["a.full-unstyled-link"]
    ready_selector = "li.grid__item"
    # `src` holds the 533 px photo. `srcset` lists the 165 px and 360 px copies, which have
    # different file names, so the shared image helper would count them as separate photos.
    image_attrs = ("src", "data-src")

    async def load_more(self, page, scroll_delay_seconds: float = 0.6) -> bool:
        """Bring the `.load-more` marker into view: the page then adds the next 20 products.

        A mouse-wheel scroll does nothing on this page (checked live), so the marker is scrolled
        into view directly. Returns False when the page has no marker (nothing left to load).
        """
        found = await page.evaluate(
            "() => { const el = document.querySelector('.load-more');"
            " if (el) el.scrollIntoView(); return Boolean(el); }"
        )
        await asyncio.sleep(max(scroll_delay_seconds, 2.5))
        return bool(found)
