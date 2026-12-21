"""Store link model (discovery output → scraping input)."""

from dataclasses import dataclass


@dataclass
class StoreLink:
    """A discovered category URL with normalized tags, ready for scraping."""

    name: str
    url: str
    tags: list[str]
    lastmod: str | None = None  # sitemap <lastmod> of the page, when the sitemap has it
