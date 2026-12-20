"""Build the prompt, the content hash and the validator for model output."""

import hashlib
import json

from .vocab import (
    CATEGORIES,
    LIST_FIELDS,
    SINGLE_FIELDS,
    SUBCATEGORIES,
    SiteFacts,
    colour_family,
    material_family,
)

_MAX_TERMS = 12


def content_hash(facts: SiteFacts) -> str:
    """Hash of name + description + image URLs: a change means the product needs new tags."""
    blob = json.dumps(
        [facts.name or "", facts.description or "", list(facts.image_urls)], ensure_ascii=False
    )
    return hashlib.sha256(blob.encode()).hexdigest()


def build_prompt(facts: SiteFacts) -> str:
    schema = {k: f"one of {v}" for k, v in SINGLE_FIELDS.items()}
    schema.update({k: f"list, each one of {v}" for k, v in LIST_FIELDS.items()})
    schema["search_terms"] = "list of up to 12 short free-text words a shopper might search"
    return (
        "You tag clothing products for a shopping search. Look at the text and the photo. "
        "Answer with one JSON object only, with exactly these keys and allowed values. "
        "Use null when you cannot tell.\n"
        f"{json.dumps(schema, indent=1)}\n\n"
        f"Name: {facts.name}\n"
        f"Description: {(facts.description or '')[:1500]}\n"
        f"Store colour: {facts.colour_name or 'unknown'}\n"
        f"Store material: {facts.material or 'unknown'}\n"
    )


def validate(raw: object, facts: SiteFacts) -> dict:
    """Return the clean tag dict. Out-of-list values are dropped; site facts replace the model's.

    Raises ValueError when raw is not an object (the caller retries or skips)."""
    if not isinstance(raw, dict):
        raise ValueError("model output is not a JSON object")
    out: dict = {}
    for name, allowed in SINGLE_FIELDS.items():
        value = raw.get(name)
        out[name] = value.strip().lower() if isinstance(value, str) else None
        if out[name] not in allowed:
            out[name] = None
    # A model often puts the subcategory in "category" or leaves "category" empty: derive it.
    raw_cat = raw.get("category")
    if (
        out["subcategory"] is None
        and isinstance(raw_cat, str)
        and raw_cat.strip().lower() in SUBCATEGORIES
    ):
        out["subcategory"] = raw_cat.strip().lower()
    if out["category"] is None and out["subcategory"] is not None:
        out["category"] = next(c for c, subs in CATEGORIES.items() if out["subcategory"] in subs)
    for name, allowed in LIST_FIELDS.items():
        values = raw.get(name)
        values = values if isinstance(values, list) else []
        clean = [v.strip().lower() for v in values if isinstance(v, str)]
        out[name] = sorted({v for v in clean if v in allowed})
    # Site facts win. A site value that maps to no word leaves the field empty, not the model's.
    if facts.colour_name:
        out["colour_family"] = colour_family(facts.colour_name)
    if facts.material:
        out["material"] = material_family(facts.material)
    if facts.gender:
        out["gender"] = facts.gender if facts.gender in SINGLE_FIELDS["gender"] else None
    terms = raw.get("search_terms")
    terms = terms if isinstance(terms, list) else []
    seen: list[str] = []
    for t in terms:
        if isinstance(t, str) and t.strip() and t.strip().lower() not in seen:
            seen.append(t.strip().lower())
    out["search_terms"] = seen[:_MAX_TERMS]
    return out


def missing_fields(tags: dict) -> list[str]:
    """Filter fields that came back empty; a retry with thinking on is worth it when many are."""
    return [k for k in SINGLE_FIELDS if tags.get(k) is None]
