"""Discovered URL model."""

from dataclasses import dataclass


@dataclass
class DiscoveredURL:
    """Represents a discovered URL with associated metadata."""

    url: str
    store_name: str
    nav_text: str | None = None
    page_title: str | None = None
    breadcrumb_text: str | None = None
    discovery_method: str = "unknown"
    depth: int = 0
    lastmod: str | None = None  # sitemap <lastmod> as written there (date or datetime)

    def __hash__(self):
        return hash(self.url)

    def __eq__(self, other):
        if isinstance(other, DiscoveredURL):
            return self.url == other.url
        return False
