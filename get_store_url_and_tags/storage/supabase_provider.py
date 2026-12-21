"""Supabase implementation of StorageProvider using RPC and products_with_tags view."""

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from ..utils.logger import get_logger
from .base import StorageProvider
from .common import item_to_dict

logger = get_logger(__name__)

PDP_LOOKUP_CHUNK = 100  # URLs per query: keeps the request URL short
ENRICH_PAGE_SIZE = 1000  # rows asked for in each enrich read
DEFAULT_UPSERT_BATCH_SIZE = 200  # products per call; override with SUPABASE_UPSERT_BATCH_SIZE


class SupabaseStorageProvider(StorageProvider):
    """Persist items via Supabase RPC upsert_product_from_json; read via products_with_tags view."""

    def __init__(
        self,
        url: str | None = None,
        key: str | None = None,
        batch_size: int | None = None,
    ) -> None:
        self._url = url or os.environ.get("SUPABASE_URL", "")
        self._key = key or os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
        self._client: Any = None
        self._batch_size = batch_size or _env_batch_size()

    def _ensure_client(self) -> None:
        if self._client is not None:
            return
        if not self._url or not self._key:
            raise ValueError(
                "Supabase storage requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY "
                "to be set (in environment or passed to the constructor)."
            )
        from supabase import create_client

        self._client = create_client(self._url, self._key)

    def connect(self) -> None:
        self._ensure_client()

    def upsert(self, item: Any) -> None:
        self._ensure_client()
        data = item_to_dict(item)
        url = data.get("item_link")
        if not url:
            raise ValueError("item must have an 'item_link' field")
        self._client.rpc("upsert_product_from_json", {"p": data}).execute()

    def upsert_many(self, items: list[Any], failed_items: list[Any] | None = None) -> int:
        """Save products in batches of ``batch_size`` (one RPC per batch). A failed batch is logged
        and retried one product at a time. Returns how many products failed and adds those to
        ``failed_items``."""
        self._ensure_client()
        failed = 0
        failed_items = [] if failed_items is None else failed_items
        rows: list[dict] = []
        sources: dict[int, Any] = {}  # id(row) -> the item it came from
        for item in items:
            data = item_to_dict(item)
            if data.get("item_link"):
                rows.append(data)
                sources[id(data)] = item
            else:
                failed += 1
                failed_items.append(item)
                logger.error("Failed to persist product: item has no 'item_link'")
        for start in range(0, len(rows), self._batch_size):
            batch = rows[start : start + self._batch_size]
            try:
                self._client.rpc("upsert_products_from_json", {"p": batch}).execute()
            except Exception as e:
                logger.error(
                    "Batch of %d products failed (%s); saving them one by one", len(batch), e
                )
                for data in batch:
                    try:
                        self._client.rpc("upsert_product_from_json", {"p": data}).execute()
                    except Exception as e2:
                        failed += 1
                        failed_items.append(sources[id(data)])
                        logger.error("Failed to persist product %s: %s", data["item_link"], e2)
        return failed

    def get_by_url(self, url: str) -> dict | None:
        self._ensure_client()
        resp = (
            self._client.from_("products_with_tags")
            .select("*")
            .eq("item_link", url)
            .limit(1)
            .execute()
        )
        if not resp.data or len(resp.data) == 0:
            return None
        row = resp.data[0]
        return dict(row) if isinstance(row, dict) else row

    def get_pdp_fetched_at(self, urls: list[str]) -> dict[str, str | None]:
        self._ensure_client()
        found: dict[str, str | None] = {}
        for start in range(0, len(urls), PDP_LOOKUP_CHUNK):
            chunk = urls[start : start + PDP_LOOKUP_CHUNK]
            resp = (
                self._client.from_("products")
                .select("item_link,pdp_fetched_at")
                .in_("item_link", chunk)
                .execute()
            )
            for row in resp.data or []:
                found[row["item_link"]] = row.get("pdp_fetched_at")
        return found

    def list_enrichment_stores(self) -> list[str]:
        self._ensure_client()
        resp = self._client.from_("stores").select("name").order("name").execute()
        return [r["name"] for r in resp.data or []]

    def list_for_enrichment(self, stores: list[str] | None) -> Iterator[dict]:
        self._ensure_client()
        last_id: int | None = None
        while True:
            # A new builder for each page: filters pile up on a reused one.
            q = (
                self._client.from_("products_with_tags")
                .select("id,store,item_name,description,color_name,material,item_image_links,tags")
                .order("id")
                .limit(ENRICH_PAGE_SIZE)
            )
            if stores:
                q = q.in_("store", stores)
            # Keyset paging, not an offset: rows can appear or vanish during a run.
            if last_id is not None:
                q = q.gt("id", last_id)
            rows = [dict(r) for r in (q.execute().data or [])]
            # The server has its own row limit, so only an empty page means the end.
            if not rows:
                return
            last_id = rows[-1]["id"]
            for start in range(0, len(rows), PDP_LOOKUP_CHUNK):
                yield from self._with_enrichment_hash(rows[start : start + PDP_LOOKUP_CHUNK])

    def _with_enrichment_hash(self, rows: list[dict]) -> list[dict]:
        resp = (
            self._client.from_("product_enrichment")
            .select("product_id,content_hash")
            .in_("product_id", [r["id"] for r in rows])
            .execute()
        )
        hashes = {r["product_id"]: r["content_hash"] for r in resp.data or []}
        for r in rows:
            r["content_hash"] = hashes.get(r["id"])
            r["tags"] = [t["name"] for t in r.get("tags") or []]
        return rows

    def save_enrichment(self, row: dict) -> None:
        self._ensure_client()
        self._client.from_("product_enrichment").upsert(row, on_conflict="product_id").execute()

    def delete_items_not_updated_since(
        self, cutoff_utc: datetime, store_names: list[str] | None = None
    ) -> int:
        """Delete from ``products`` where ``updated_at`` < cutoff; ``product_tags`` cascade."""
        self._ensure_client()
        if cutoff_utc.tzinfo is None:
            cutoff_utc = cutoff_utc.replace(tzinfo=UTC)
        cutoff_utc = cutoff_utc.astimezone(UTC)
        cutoff_iso = cutoff_utc.isoformat().replace("+00:00", "Z")

        # postgrest-py v2+: delete() returns SyncFilterRequestBuilder — no chained .select().
        # Use count=exact + minimal return to get a delete count without row bodies.
        from postgrest.types import CountMethod, ReturnMethod

        q = (
            self._client.table("products")
            .delete(count=CountMethod.exact, returning=ReturnMethod.minimal)
            .lt("updated_at", cutoff_iso)
        )
        if store_names:
            q = q.in_("store", store_names)
        resp = q.execute()
        # Tests may mock response.count with a MagicMock; only trust real numeric counts.
        if isinstance(resp.count, int):
            return resp.count
        data = resp.data
        if data is None:
            return 0
        return len(data)

    def hidden_product_counts(self) -> dict[str, int]:
        """Per store, the products the catalog hides (``last_seen_at`` older than the limit)."""
        self._ensure_client()
        resp = self._client.rpc("hidden_product_counts", {}).execute()
        return {
            row["store"]: int(row["hidden"])
            for row in resp.data or []
            if isinstance(row, dict) and row.get("store") is not None
        }


def _env_batch_size() -> int:
    raw = os.environ.get("SUPABASE_UPSERT_BATCH_SIZE", "")
    try:
        n = int(raw)
    except ValueError:
        return DEFAULT_UPSERT_BATCH_SIZE
    return n if n > 0 else DEFAULT_UPSERT_BATCH_SIZE
