"""The enrich command: tag products that have no LLM tags or whose content changed."""

import logging
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, datetime

from .ollama_client import OllamaClient, fetch_image_b64
from .prompt import build_prompt, content_hash, missing_fields, validate
from .vocab import ENRICHMENT_VERSION, SINGLE_FIELDS, SiteFacts

logger = logging.getLogger(__name__)

_GENDER_TAGS = {"womens": "womens", "mens": "mens", "kids": "kids", "unisex": "unisex"}


@dataclass
class EnrichResult:
    tagged: int = 0
    skipped: int = 0
    failed: int = 0
    retries: int = 0
    photo_seconds: float = 0.0
    model_seconds: float = 0.0
    elapsed_seconds: float = 0.0

    @property
    def attempted(self) -> int:
        return self.tagged + self.failed

    @property
    def avg_photo_seconds(self) -> float:
        return self.photo_seconds / self.attempted if self.attempted else 0.0

    @property
    def avg_model_seconds(self) -> float:
        return self.model_seconds / self.attempted if self.attempted else 0.0

    @property
    def products_per_minute(self) -> float:
        return self.attempted * 60 / self.elapsed_seconds if self.elapsed_seconds > 0 else 0.0

    def summary(self) -> str:
        return (
            f"enrich totals: products {self.attempted}, failed {self.failed}, "
            f"retries {self.retries}, avg photo {self.avg_photo_seconds:.2f}s, "
            f"avg model {self.avg_model_seconds:.2f}s, "
            f"{self.products_per_minute:.1f} products/min"
        )


@dataclass
class TagTiming:
    """Where the time went for one product (filled in by tag_one, even when it raises)."""

    photo_seconds: float = 0.0
    model_seconds: float = 0.0
    retried: bool = False


def site_facts(row: dict) -> SiteFacts:
    genders = sorted(
        {_GENDER_TAGS[t.lower()] for t in row.get("tags") or [] if t.lower() in _GENDER_TAGS}
    )
    return SiteFacts(
        name=row.get("item_name") or "",
        description=row.get("description"),
        colour_name=row.get("color_name"),
        material=row.get("material"),
        gender=genders[0]
        if len(genders) == 1
        else None,  # two genders on a page: let the model say
        image_urls=list(row.get("item_image_links") or []),
    )


def tag_one(
    client: OllamaClient,
    facts: SiteFacts,
    fetch_image: Callable[[str], str | None] = fetch_image_b64,
    timing: TagTiming | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict:
    """Tag one product. Retry once with thinking on when the output fails validation."""
    timing = timing if timing is not None else TagTiming()
    prompt = build_prompt(facts)
    start = clock()
    image = fetch_image(facts.image_urls[0]) if facts.image_urls else None
    timing.photo_seconds = clock() - start

    def ask(think: bool) -> dict:
        began = clock()
        try:
            return client.tag(prompt, image, think=think)
        finally:
            timing.model_seconds += clock() - began

    try:
        tags = validate(ask(False), facts)
        if len(missing_fields(tags)) < len(SINGLE_FIELDS):
            return tags
    except ValueError:
        pass
    timing.retried = True
    return validate(ask(True), facts)


def _record(result: EnrichResult, product_id: object, timing: TagTiming, outcome: str) -> None:
    result.photo_seconds += timing.photo_seconds
    result.model_seconds += timing.model_seconds
    result.retries += timing.retried
    logger.debug(
        "enrich product %s %s: photo %.2fs, model %.2fs, retry %s",
        product_id,
        outcome,
        timing.photo_seconds,
        timing.model_seconds,
        "yes" if timing.retried else "no",
    )


def _tag_row(client, row, facts, fetch_image, clock):
    """Worker body: tag one product. Returns (tags or None, error or None, timing)."""
    timing = TagTiming()
    try:
        return tag_one(client, facts, fetch_image, timing, clock), None, timing
    except Exception as exc:  # noqa: BLE001 - one bad product must not stop the other workers
        return None, exc, timing


def enrich(
    storage,
    client: OllamaClient,
    stores: list[str] | None = None,
    limit: int | None = None,
    force: bool = False,
    fetch_image: Callable[[str], str | None] = fetch_image_b64,
    clock: Callable[[], float] = time.monotonic,
    workers: int = 1,
) -> EnrichResult:
    """Tag products with `workers` threads. Only the calling thread saves and counts, so each
    product is saved once and the storage client is never used from two threads.
    `limit` counts the products to tag; skipped products do not count."""
    result = EnrichResult()
    run_start = clock()
    todo = []
    for row in storage.list_for_enrichment(stores):
        facts = site_facts(row)
        digest = content_hash(facts)
        if row.get("content_hash") == digest and not force:
            result.skipped += 1
            continue
        todo.append((row, facts, digest))
        # Stop here, before the next row is asked for, so no further page is read.
        if limit is not None and len(todo) >= limit:
            break
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {
            pool.submit(_tag_row, client, row, facts, fetch_image, clock): (row, digest)
            for row, facts, digest in todo
        }
        for future in as_completed(futures):
            row, digest = futures[future]
            tags, exc, timing = future.result()
            if exc is not None:
                logger.warning("enrich failed for product %s: %s", row["id"], exc)
                result.failed += 1
                _record(result, row["id"], timing, "failed")
                continue
            _record(result, row["id"], timing, "tagged")
            try:
                terms = tags.pop("search_terms")
                storage.save_enrichment(
                    {
                        "product_id": row["id"],
                        "content_hash": digest,
                        "tags": tags,
                        "search_terms": terms,
                        "enrichment_model": client.model,
                        "enrichment_version": ENRICHMENT_VERSION,
                        "enriched_at": datetime.now(UTC).isoformat(),
                    }
                )
            except Exception as save_exc:  # noqa: BLE001 - a failed save must not stop the batch
                logger.warning("enrich save failed for product %s: %s", row["id"], save_exc)
                result.failed += 1
                continue
            result.tagged += 1
    result.elapsed_seconds = clock() - run_start
    logger.info(result.summary())
    return result
