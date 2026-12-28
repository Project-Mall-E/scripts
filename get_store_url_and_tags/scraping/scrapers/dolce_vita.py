"""Dolce Vita (dolcevita.com) shoe listing scraper. The grid is Fast Simon's (see fast_simon.py).

The store sells women's shoes and its addresses name no gender, so the parser adds the "Womens"
and "Shoes" tags to every page it reads.
"""

from ..fast_simon import FastSimonScraper

STORE_NAME = "DolceVita"


class DolceVitaScraper(FastSimonScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.dolcevita.com"
    store_tags = ("Womens", "Shoes")
