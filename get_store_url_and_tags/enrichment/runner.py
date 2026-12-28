"""The enrich command: tag products that have no LLM tags or whose content changed."""

import logging
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import islice

from .ollama_client import ModelAnswerError, OllamaClient, fetch_image_b64
from .prompt import (
    build_priority_prompt,
    build_prompt,
    content_hash,
    merge_priority,
    missing_fields,
    validate,
)
from .vocab import (
    ENRICHMENT_VERSION,
    KIDS_SECTIONS,
    LIST_FIELDS,
    PRIORITY_FIELDS,
    SINGLE_FIELDS,
    SiteFacts,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_SECONDS = 60  # model time for one product, first attempt and retry together
TOP_DROPPED = 20

_GENDER_TAGS = {"womens": "womens", "mens": "mens", "kids": "kids", "unisex": "unisex"}


@dataclass
class StoreCounts:
    tagged: int = 0
    skipped: int = 0
    failed: int = 0


@dataclass
class EnrichResult:
    by_store: dict[str, StoreCounts] = field(default_factory=dict)
    retries: int = 0
    second_questions: int = 0
    photo_seconds: float = 0.0
    model_seconds: float = 0.0
    elapsed_seconds: float = 0.0
    dropped: Counter[tuple[str, str]] = field(default_factory=Counter)  # (field, value)

    @property
    def tagged(self) -> int:
        return sum(c.tagged for c in self.by_store.values())

    @property
    def skipped(self) -> int:
        return sum(c.skipped for c in self.by_store.values())

    @property
    def failed(self) -> int:
        return sum(c.failed for c in self.by_store.values())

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
            f"retries {self.retries}, second questions {self.second_questions}, "
            f"avg photo {self.avg_photo_seconds:.2f}s, "
            f"avg model {self.avg_model_seconds:.2f}s, "
            f"{self.products_per_minute:.1f} products/min"
        )

    def dropped_summaries(self) -> list[str]:
        """The totals of the values not in the word lists, then the most frequent ones."""
        by_field = dict.fromkeys([*SINGLE_FIELDS, *LIST_FIELDS], 0)
        for (name, _), count in self.dropped.items():
            by_field[name] += count
        totals = ", ".join(f"{name} {count}" for name, count in by_field.items())
        ranked = sorted(self.dropped.items(), key=lambda item: (-item[1], item[0]))
        return [f"enrich dropped values: total {self.dropped.total()} ({totals})"] + [
            f"enrich dropped value: {name} {value!r} x{count}"
            for (name, value), count in ranked[:TOP_DROPPED]
        ]

    def store_summaries(self) -> list[str]:
        return [
            f"enrich store {name}: tagged {c.tagged}, skipped {c.skipped}, failed {c.failed}"
            for name, c in self.by_store.items()
        ]


@dataclass
class TagTiming:
    """Where the time went for one product (filled in by tag_one, even when it raises)."""

    photo_seconds: float = 0.0
    model_seconds: float = 0.0
    retried: bool = False
    asked_again: bool = False  # the second question, for the priority fields
    attempts: list[str] = field(default_factory=list)  # one text per model call, for the log
    dropped: list[tuple[str, str]] = field(default_factory=list)  # from the answer that is used


def site_facts(row: dict) -> SiteFacts:
    tags = {t.lower() for t in row.get("tags") or []}
    genders = sorted({_GENDER_TAGS[t] for t in tags if t in _GENDER_TAGS})
    return SiteFacts(
        name=row.get("item_name") or "",
        description=row.get("description"),
        colour_name=row.get("color_name"),
        material=row.get("material"),
        gender=genders[0] if len(genders) == 1 else None,  # two genders: a hint for the model
        image_urls=list(row.get("item_image_links") or []),
        store=row.get("store"),
        category_pages=list(row.get("category_pages") or []),
        genders=genders,
        kids_sections=[s for s in KIDS_SECTIONS if s in tags],
        size_ranges=list(row.get("size_ranges") or []),
    )


def tag_one(
    client: OllamaClient,
    facts: SiteFacts,
    fetch_image: Callable[[str], str | None] = fetch_image_b64,
    timing: TagTiming | None = None,
    clock: Callable[[], float] = time.monotonic,
    max_seconds: float = DEFAULT_MAX_SECONDS,
) -> dict:
    """Tag one product. Retry once with thinking on when the output fails validation, then ask
    once for the priority fields when the gender is still empty.

    The model calls share `max_seconds`: each gets what is left as its timeout."""
    timing = timing if timing is not None else TagTiming()
    prompt = build_prompt(facts)
    start = clock()
    image = fetch_image(facts.image_urls[0]) if facts.image_urls else None
    timing.photo_seconds = clock() - start

    def ask(think: bool, question: str = prompt, label: str = "") -> dict:
        stats: dict = {}
        left = max_seconds - timing.model_seconds
        began = clock()
        try:
            return client.tag(question, image, think=think, timeout=left, stats=stats)
        finally:
            seconds = clock() - began
            timing.model_seconds += seconds
            values = "".join(f", {k}={v}" for k, v in stats.items())
            name = label or ("retry" if think else "first")
            timing.attempts.append(f"{name} attempt {seconds:.1f}s{values}")

    def first_answer() -> dict:
        try:
            dropped: list[tuple[str, str]] = []
            tags = validate(ask(False), facts, dropped)
            if len(missing_fields(tags)) < len(SINGLE_FIELDS):
                timing.dropped = dropped
                return tags
            problem: ValueError = ModelAnswerError("the model filled no filter field")
        except ValueError as exc:
            problem = exc
        if timing.model_seconds >= max_seconds:
            raise ModelAnswerError(f"{problem}; no time left for a retry") from problem
        timing.retried = True
        return validate(ask(True), facts, timing.dropped)

    tags = first_answer()
    if tags["gender"] is not None or timing.model_seconds >= max_seconds:
        return tags
    empty = [name for name in PRIORITY_FIELDS if tags[name] is None]
    timing.asked_again = True
    try:
        raw = ask(False, build_priority_prompt(facts, empty), "second question")
    except (ValueError, OSError) as exc:  # the first answer is good: keep it
        logger.debug("second question failed: %s", exc)
        return tags
    return merge_priority(tags, raw, facts, timing.dropped)


def _record(result: EnrichResult, product_id: object, timing: TagTiming, outcome: str) -> None:
    result.photo_seconds += timing.photo_seconds
    result.model_seconds += timing.model_seconds
    result.retries += timing.retried
    result.second_questions += timing.asked_again
    result.dropped.update(timing.dropped)
    logger.debug(
        "enrich product %s %s: photo %.2fs, model %.2fs, retry %s, dropped %s",
        product_id,
        outcome,
        timing.photo_seconds,
        timing.model_seconds,
        "yes" if timing.retried else "no",
        ", ".join(f"{name}={value!r}" for name, value in timing.dropped) or "none",
    )


def _tag_row(client, row, facts, fetch_image, clock, max_seconds):
    """Worker body: tag one product. Returns (tags or None, error or None, timing)."""
    timing = TagTiming()
    try:
        tags = tag_one(client, facts, fetch_image, timing, clock, max_seconds)
        return tags, None, timing
    except Exception as exc:  # noqa: BLE001 - one bad product must not stop the other workers
        return None, exc, timing


def _products_to_tag(
    storage, store: str, force: bool, counts: StoreCounts, later: list[tuple]
) -> Iterator[tuple]:
    """One store's products that need tags and have no store gender, lowest id first; counts the
    ones it skips. The ones with a store gender are put in `later`."""
    for row in storage.list_for_enrichment([store]):
        facts = site_facts(row)
        digest = content_hash(facts)
        if row.get("content_hash") == digest and not force:
            counts.skipped += 1
            continue
        item = row, facts, digest, counts
        if facts.genders:
            later.append(item)
        else:
            yield item


def _take_turns(queues: list[Iterator]) -> Iterator:
    """One item from each queue in turn; an empty queue drops out."""
    while queues:
        for queue in list(queues):
            item = next(queue, None)
            if item is None:
                queues.remove(queue)
            else:
                yield item


def _in_order(storage, names: list[str], force: bool, by_store: dict) -> Iterator[tuple]:
    """Every store's products with no store gender first, then the rest; the stores take turns."""
    later: dict[str, list[tuple]] = {n: [] for n in names}
    yield from _take_turns(
        [_products_to_tag(storage, n, force, by_store[n], later[n]) for n in names]
    )
    yield from _take_turns([iter(later[n]) for n in names])


def enrich(
    storage,
    client: OllamaClient,
    stores: list[str] | None = None,
    limit: int | None = None,
    force: bool = False,
    fetch_image: Callable[[str], str | None] = fetch_image_b64,
    clock: Callable[[], float] = time.monotonic,
    workers: int = 1,
    max_seconds: float = DEFAULT_MAX_SECONDS,
) -> EnrichResult:
    """Tag products with `workers` threads. Only the calling thread saves and counts, so each
    product is saved once and the storage client is never used from two threads.
    Products with no store gender come first.
    The stores take turns, one product each, so a stopped or limited run covers all of them.
    `limit` counts the products to tag; skipped products do not count."""
    result = EnrichResult()
    run_start = clock()
    names = [n for n in dict.fromkeys(stores or storage.list_enrichment_stores()) if n]
    result.by_store = {name: StoreCounts() for name in names}
    # islice asks for no product past the limit.
    todo = list(islice(_in_order(storage, names, force, result.by_store), limit))
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {
            pool.submit(_tag_row, client, row, facts, fetch_image, clock, max_seconds): (
                row,
                digest,
                counts,
            )
            for row, facts, digest, counts in todo
        }
        for future in as_completed(futures):
            row, digest, counts = futures[future]
            tags, exc, timing = future.result()
            if exc is not None:
                logger.warning(
                    "enrich failed for product %s: %s (%s)",
                    row["id"],
                    exc,
                    "; ".join(timing.attempts) or "no model call",
                )
                counts.failed += 1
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
                counts.failed += 1
                continue
            counts.tagged += 1
    result.elapsed_seconds = clock() - run_start
    for line in result.store_summaries():
        logger.info(line)
    logger.info(result.summary())
    for line in result.dropped_summaries():
        logger.info(line)
    return result
