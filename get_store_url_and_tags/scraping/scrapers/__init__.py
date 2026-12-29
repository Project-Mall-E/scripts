"""
Per-store product parsers (scrapers). Importing this package imports every store module;
each scraper class registers itself under its STORE_NAME (see BaseScraper.__init_subclass__).

How to add a new parser: see README section 3. In short, add scrapers/<store_slug>.py with a
CardScraper subclass (selectors only), then import the module below.
"""

from ..base import SCRAPER_REGISTRY, BaseScraper

# Each import registers the store's scraper class.
from . import (  # noqa: F401
    abercrombie,
    alo_yoga,
    altardstate,
    american_eagle,
    birkenstock,
    bonobos,
    brandy_melville,
    buck_mason,
    carhartt,
    chubbies,
    dolce_vita,
    dr_martens,
    edikted,
    express,
    gap,
    garage,
    gymshark,
    hollister,
    jcrew,
    johnnie_o,
    kendra_scott,
    mack_weldon,
    nike,
    on,
    princess_polly,
    psycho_bunny,
    puma,
    saucony,
    skims,
    steve_madden,
    untuckit,
    vuori,
)


def get_scraper_for_store(store_name: str) -> BaseScraper | None:
    """Return a scraper instance for the given store name, or None if none is implemented."""
    scraper_class = SCRAPER_REGISTRY.get(store_name)
    if scraper_class is None:
        return None
    return scraper_class()


def get_registered_store_names() -> list[str]:
    """Return list of store names that have a scraper (for debugging or docs)."""
    return list(SCRAPER_REGISTRY.keys())
