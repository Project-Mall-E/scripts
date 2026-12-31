"""Supabase implementation of StorageProvider using RPC and products_with_tags view."""

import os
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

from ..utils.logger import get_logger
from ..utils.product_key import product_key, store_of_keyed_link
from .base import StorageProvider
from .common import item_to_dict

logger = get_logger(__name__)

PDP_LOOKUP_CHUNK = 100  # URLs per query: keeps the request URL short
ENRICH_PAGE_SIZE = 1000  # rows asked for in each enrich read
SAVED_LINKS_PAGE_SIZE = 1000  # rows asked for in each read of a store's saved addresses
DEFAULT_UPSERT_BATCH_SIZE = 200  # products per call; override with SUPABASE_UPSERT_BATCH_SIZE
STATEMENT_TIMEOUT_CODE = "57014"  # Postgres cancelled the statement after its time limit
TIMEOUT_RETRY_WAIT_SECONDS = 5.0  # lets a save that holds the same rows finish


class SupabaseStorageProvider(StorageProvider):
    """Persist items via Supabase RPC upsert_product_from_json; read via products_with_tags view."""

    def __init__(
        self,
        url: str | None = None,
        key: str | None = None,
        batch_size: int | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._url = url or os.environ.get("SUPABASE_URL", "")
        self._key = key or os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
        self._client: Any = None
        self._batch_size = batch_size or _env_batch_size()
        self._sleep = sleep
        # store -> product key -> the address its row is stored under; read once for each store
        self._saved_links: dict[str, dict[str, str]] = {}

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
        data["item_link"] = self._stored_link(data.get("store", ""), url)
        self._client.rpc("upsert_product_from_json", {"p": data}).execute()

    def upsert_many(self, items: list[Any], failed_items: list[Any] | None = None) -> int:
        """Save products in batches of ``batch_size`` (one RPC per batch). A batch that hits the
        statement timeout is sent once more after a short wait. A batch that still fails is split
        in halves until a part is saved or holds one product. Returns how many products failed and
        adds those to ``failed_items``."""
        self._ensure_client()
        failed_items = [] if failed_items is None else failed_items
        already_failed = len(failed_items)
        rows: list[dict] = []
        sources: dict[int, Any] = {}  # id(row) -> the item it came from
        for item in items:
            data = item_to_dict(item)
            if data.get("item_link"):
                data["item_link"] = self._stored_link(data.get("store", ""), data["item_link"])
                rows.append(data)
                sources[id(data)] = item
            else:
                failed_items.append(item)
                logger.error("Failed to persist product: item has no 'item_link'")
        for start in range(0, len(rows), self._batch_size):
            batch = rows[start : start + self._batch_size]
            error = self._send_batch(batch)
            if error is not None and getattr(error, "code", None) == STATEMENT_TIMEOUT_CODE:
                self._sleep(TIMEOUT_RETRY_WAIT_SECONDS)
                error = self._send_batch(batch)
            if error is not None:
                failed_items.extend(sources[id(data)] for data in self._save_in_parts(batch))
        return len(failed_items) - already_failed

    def _save_in_parts(self, rows: list[dict]) -> list[dict]:
        """Save rows of a failed batch in halves; a single row uses the one-product RPC, which
        also works when the batch RPC does not. Returns the rows that could not be saved."""
        if len(rows) == 1:
            return [] if self._send_one(rows[0]) is None else rows
        failed: list[dict] = []
        middle = len(rows) // 2
        for part in (rows[:middle], rows[middle:]):
            if len(part) == 1 or self._send_batch(part) is not None:
                failed.extend(self._save_in_parts(part))
        return failed

    def _send_batch(self, rows: list[dict]) -> Exception | None:
        return self._send("upsert_products_from_json", rows, len(rows), f"Batch of {len(rows)}")

    def _send_one(self, row: dict) -> Exception | None:
        return self._send("upsert_product_from_json", row, 1, f"Product {row['item_link']}")

    def _send(self, rpc: str, payload: Any, size: int, what: str) -> Exception | None:
        """One save call. A failure is logged and returned, so that the other products go on."""
        started = time.monotonic()
        try:
            self._client.rpc(rpc, {"p": payload}).execute()
        except Exception as e:
            logger.error(
                "%s: save call failed (size %d, code %s, %.1f s): %s",
                what,
                size,
                getattr(e, "code", None) or type(e).__name__,
                time.monotonic() - started,
                e,
            )
            return e
        return None

    def _stored_link(self, store: str, link: str) -> str:
        """The address to save the product under: the one its row already has, else `link`.
        A failed read raises, so that no second row is written for a product that has one."""
        key = product_key(store, link)
        if key is None:
            return link
        if store not in self._saved_links:
            self._saved_links[store] = self._read_saved_links(store)
        return self._saved_links[store].get(key, link)

    def _read_saved_links(self, store: str) -> dict[str, str]:
        links: dict[str, str] = {}
        last_id: int | None = None
        while True:
            q = (
                self._client.from_("products")
                .select("id,item_link")
                .eq("store", store)
                .order("id")
                .limit(SAVED_LINKS_PAGE_SIZE)
            )
            if last_id is not None:
                q = q.gt("id", last_id)
            rows = q.execute().data or []
            if not rows:
                return links
            last_id = rows[-1]["id"]
            for row in rows:
                key = product_key(store, row["item_link"])
                if key is not None:
                    links.setdefault(key, row["item_link"])  # of two rows, the older one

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
        asked: dict[str, list[str]] = {}  # stored address -> the addresses asked for
        for url in urls:
            store = store_of_keyed_link(url)
            stored = self._stored_link(store, url) if store else url
            asked.setdefault(stored, []).append(url)
        lookups = list(asked)
        for start in range(0, len(lookups), PDP_LOOKUP_CHUNK):
            chunk = lookups[start : start + PDP_LOOKUP_CHUNK]
            resp = (
                self._client.from_("products")
                .select("item_link,pdp_fetched_at")
                .in_("item_link", chunk)
                .execute()
            )
            for row in resp.data or []:
                for url in asked.get(row["item_link"], []):
                    found[url] = row.get("pdp_fetched_at")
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
        ids = [r["id"] for r in rows]
        resp = self._client.from_("products").select("id,size_ranges").in_("id", ids).execute()
        ranges = {r["id"]: r.get("size_ranges") for r in resp.data or []}
        pages: dict[int, list[str]] = {}
        resp = (
            self._client.from_("product_categories")
            .select("product_id,category_url")
            .in_("product_id", ids)
            .order("category_url")
            .execute()
        )
        for r in resp.data or []:
            pages.setdefault(r["product_id"], []).append(r["category_url"])
        for r in rows:
            r["size_ranges"] = ranges.get(r["id"]) or []
            r["category_pages"] = pages.get(r["id"], [])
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
