"""The enrich command: tag products that have no LLM tags or whose content changed."""

import logging
from collections.abc import Callable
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
) -> dict:
    """Tag one product. Retry once with thinking on when the output fails validation."""
    prompt = build_prompt(facts)
    image = fetch_image(facts.image_urls[0]) if facts.image_urls else None
    try:
        tags = validate(client.tag(prompt, image, think=False), facts)
        if len(missing_fields(tags)) < len(SINGLE_FIELDS):
            return tags
    except ValueError:
        pass
    return validate(client.tag(prompt, image, think=True), facts)


def enrich(
    storage,
    client: OllamaClient,
    stores: list[str] | None = None,
    limit: int | None = None,
    force: bool = False,
    fetch_image: Callable[[str], str | None] = fetch_image_b64,
) -> EnrichResult:
    result = EnrichResult()
    for row in storage.list_for_enrichment(stores, limit):
        facts = site_facts(row)
        digest = content_hash(facts)
        if row.get("content_hash") == digest and not force:
            result.skipped += 1
            continue
        try:
            tags = tag_one(client, facts, fetch_image)
        except Exception as exc:  # noqa: BLE001 - one bad product must not stop the batch
            logger.warning("enrich failed for product %s: %s", row["id"], exc)
            result.failed += 1
            continue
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
        result.tagged += 1
    return result
