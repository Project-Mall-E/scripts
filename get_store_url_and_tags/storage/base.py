"""Abstract storage interface. No assumptions about the underlying storage mechanism."""

from abc import ABC, abstractmethod
from collections.abc import Iterator
from datetime import datetime
from typing import Any

from ..utils.logger import get_logger

logger = get_logger(__name__)


def _link(item: Any) -> Any:
    return getattr(item, "item_link", None) or (
        item.get("item_link") if isinstance(item, dict) else None
    )


class StorageProvider(ABC):
    """Abstract base class for persisting and retrieving items by URL."""

    def connect(self) -> None:
        """Open the client now; raise when the settings are missing. Default: nothing to open."""
        return None

    @abstractmethod
    def upsert(self, item: Any) -> None:
        """Insert or update a single item."""
        ...

    def upsert_many(self, items: list[Any], failed_items: list[Any] | None = None) -> int:
        """Insert or update many items; return how many failed, and add those to ``failed_items``.
        A failure is logged and does not stop the rest. Backends that can save in bulk override this."""
        failed = 0
        for item in items:
            try:
                self.upsert(item)
            except Exception as e:
                failed += 1
                if failed_items is not None:
                    failed_items.append(item)
                logger.error("Failed to persist product %s: %s", _link(item), e)
        return failed

    @abstractmethod
    def get_by_url(self, url: str) -> Any | None:
        """Return the stored item for the given URL, or None if not found."""
        ...

    def get_pdp_fetched_at(self, urls: list[str]) -> dict[str, str | None]:
        """Map each stored URL to when its product page was last read (ISO 8601) or None.

        A URL that is not stored is left out. Backends that cannot answer return {}, and the
        caller then treats every product as new."""
        return {}

    def list_enrichment_stores(self) -> list[str]:
        """Names of every store that can have products, in a fixed order."""
        raise NotImplementedError("list_enrichment_stores is not implemented for this backend")

    def list_for_enrichment(self, stores: list[str] | None) -> Iterator[dict]:
        """Every product, lowest id first, with its stored enrichment hash: dicts with id, store,
        item_name, description, color_name, material, item_image_links, tags (names),
        content_hash. Rows are read as they are consumed, so a caller can stop early."""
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
