"""Abstract storage interface. No assumptions about the underlying storage mechanism."""

from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any


class StorageProvider(ABC):
    """Abstract base class for persisting and retrieving items by URL."""

    @abstractmethod
    def upsert(self, item: Any) -> None:
        """Insert or update a single item."""
        ...

    @abstractmethod
    def get_by_url(self, url: str) -> Any | None:
        """Return the stored item for the given URL, or None if not found."""
        ...

    def get_pdp_fetched_at(self, urls: list[str]) -> dict[str, str | None]:
        """Map each stored URL to when its product page was last read (ISO 8601) or None.

        A URL that is not stored is left out. Backends that cannot answer return {}, and the
        caller then treats every product as new."""
        return {}

    def list_for_enrichment(self, stores: list[str] | None, limit: int | None) -> list[dict]:
        """Products with their stored enrichment hash: dicts with id, store, item_name,
        description, color_name, material, item_image_links, tags (names), content_hash."""
        raise NotImplementedError("list_for_enrichment is not implemented for this backend")

    def save_enrichment(self, row: dict) -> None:
        """Store one enrichment row (product_id, content_hash, tags, search_terms, model, ...)."""
        raise NotImplementedError("save_enrichment is not implemented for this backend")

    def delete_items_not_updated_since(
        self, cutoff_utc: datetime, store_names: list[str] | None = None
    ) -> int:
        """Remove items last updated before ``cutoff_utc``; optional ``store_names`` scopes the delete.

        Returns the number of rows removed. Backends that do not support cleanup should raise
        :class:`NotImplementedError`.
        """
        raise NotImplementedError(
            "delete_items_not_updated_since is not implemented for this storage backend"
        )

    def hidden_product_counts(self) -> dict[str, int]:
        """Per store, how many stored products the catalog hides because they were not seen for a
        long time. Backends without that feature return {}."""
        return {}
