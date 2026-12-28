"""Steve Madden (stevemadden.com) shoe listing scraper. The grid is Fast Simon's (see
fast_simon.py), drawn inside a shadow root that the page's HTML leaves out, so the parser copies
it into the page before the page is read.

The store lists only shoe pages, and each address names women, men or kids, so the parser adds
just the "Shoes" tag.
"""

import re

from bs4.element import Tag

from ..fast_simon import FastSimonScraper

STORE_NAME = "SteveMadden"
# Puts a copy of the grid's shadow root in the page itself, replacing an earlier copy.
_COPY_GRID = """() => {
    const root = document.querySelector("#fast-simon-serp-app")?.shadowRoot;
    if (!root) return;
    document.querySelector("#grid-copy")?.remove();
    const copy = document.createElement("div");
    copy.id = "grid-copy";
    copy.hidden = true;
    copy.innerHTML = root.innerHTML;
    document.body.appendChild(copy);
}"""
_WORD_RE = re.compile(r"[A-Z]+(?:'[A-Z]*)?")


class SteveMaddenScraper(FastSimonScraper):
    STORE_NAME = STORE_NAME
    BASE_URL = "https://www.stevemadden.com"
    store_tags = ("Shoes",)

    async def wait_until_settled(self, page) -> None:
        await page.evaluate(_COPY_GRID)

    def extract_name(self, card: Tag) -> str | None:
        """The site writes names in capitals; each word keeps only its first one."""
        name = super().extract_name(card)
        return _WORD_RE.sub(lambda word: word.group().capitalize(), name) if name else None
