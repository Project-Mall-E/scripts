"""Build the prompt, the content hash and the validator for model output."""

import hashlib
import json
import re
from urllib.parse import unquote, urlsplit

from ..tagging.gender import ADULT_NAMES
from ..tagging.rules import NOT_A_CHILD_RE
from ..tagging.size_ranges import name_size_ranges, ordered, page_size_ranges
from .vocab import (
    CATEGORIES,
    LIST_FIELDS,
    PRIORITY_FIELDS,
    SINGLE_FIELDS,
    SUBCATEGORIES,
    SiteFacts,
    colour_family,
    material_family,
)

_MAX_TERMS = 12
_MAX_DROPPED_CHARS = 60
_MAX_PAGES = 8

# What a description must say before a size range of the model is kept. A name and a page address
# are read with the stricter rules of tagging/size_ranges.py.
_RANGE_TEXT: dict[str, str] = {
    "standard": r"\b(?:regular|standard|straight)[- ]sizes?\b",
    "plus": r"\bplus[- ]sizes?\b|\bcurve (?:fit|sizes?|collection)\b",
    "petite": r"\bpetite (?:sizes?|sizing|fit|lengths?|collection)\b|\b(?:for|our) petites?\b",
    "tall": r"\btall (?:sizes?|sizing|fit|lengths?|collection)\b",
    "big-tall": r"\bbig\s*(?:&|and|\+)\s*tall\b",
    "maternity": r"\bmaternity\b|\bpregnan(?:t|cy)\b",
}

# The words that show a kids section, in the name, a page address or the description.
_SECTION_TEXT: dict[str, str] = {
    "girls": r"\bgirls?\b",
    "boys": r"\bboys?\b",
    "toddler": r"\btoddlers?\b",
    "baby": r"\b(?:baby|babies|infants?|newborn)\b",
}

_RULES = (
    "gender, kids_section and size_range matter most: answer them first. Use null when the text "
    "and the photo do not show the answer; a wrong label is worse than no label. kids_section is "
    "only for children's products: use it only when the text names girls, boys, toddler or baby.\n"
    "Never judge the body of a person in the photo. size_range comes only from the text: use it "
    "only when the name, the description, a category page or the store says it, else null.\n"
)


def content_hash(facts: SiteFacts) -> str:
    """Hash of name + description + image URLs: a change means the product needs new tags."""
    blob = json.dumps(
        [facts.name or "", facts.description or "", list(facts.image_urls)], ensure_ascii=False
    )
    return hashlib.sha256(blob.encode()).hexdigest()


def _page_path(url: str) -> str:
    return unquote(urlsplit(url).path).rstrip("/")


def _facts_text(facts: SiteFacts, description_chars: int) -> str:
    pages = ", ".join(_page_path(u) for u in facts.category_pages[:_MAX_PAGES])
    return (
        f"Name: {facts.name}\n"
        f"Description: {(facts.description or '')[:description_chars]}\n"
        f"Store: {facts.store or 'unknown'}\n"
        f"Category pages: {pages or 'unknown'}\n"
        f"Store gender: {', '.join(facts.genders or filter(None, [facts.gender])) or 'unknown'}\n"
        f"Store kids section: {', '.join(facts.kids_sections) or 'unknown'}\n"
        f"Store size range: {', '.join(facts.size_ranges) or 'unknown'}\n"
    )


def build_prompt(facts: SiteFacts) -> str:
    schema = {k: f"one of {v}" for k, v in SINGLE_FIELDS.items()}
    schema.update({k: f"list, each one of {v}" for k, v in LIST_FIELDS.items()})
    schema["search_terms"] = "list of up to 12 short free-text words a shopper might search"
    return (
        "You tag clothing products for a shopping search. Look at the text and the photo. "
        "Answer with one JSON object only, with exactly these keys and allowed values. "
        "Use null when you cannot tell.\n"
        f"{_RULES}"
        f"{json.dumps(schema, indent=1)}\n\n"
        f"{_facts_text(facts, 1500)}"
        f"Store colour: {facts.colour_name or 'unknown'}\n"
        f"Store material: {facts.material or 'unknown'}\n"
    )


def build_priority_prompt(facts: SiteFacts, fields: list[str]) -> str:
    """The short second question, for the priority fields that are still empty."""
    schema = {k: f"one of {SINGLE_FIELDS[k]}" for k in fields}
    return (
        "Who is this clothing product for? Look at the text and the photo. Answer with one JSON "
        "object only, with exactly these keys and allowed values.\n"
        f"{_RULES}"
        f"{json.dumps(schema)}\n\n"
        f"{_facts_text(facts, 600)}"
    )


def _named_ranges(facts: SiteFacts) -> list[str]:
    """The ranges that the store states in the product name or a category page address. The saved
    ranges of a product lag behind these until the store is read again."""
    store = facts.store or ""
    found = set(name_size_ranges(store, facts.name))
    for url in facts.category_pages:
        found.update(page_size_ranges(store, url))
    return ordered(found)


def _range_in_description(size_range: str, facts: SiteFacts) -> bool:
    return bool(re.search(_RANGE_TEXT[size_range], (facts.description or "").lower()))


def _all_text(facts: SiteFacts) -> str:
    pages = " ".join(_page_path(u) for u in facts.category_pages)
    return f"{facts.name} {pages} {facts.description or ''}".lower()


def _section_in_text(section: str, facts: SiteFacts) -> bool:
    text = _all_text(facts)
    return bool(re.search(_SECTION_TEXT[section], NOT_A_CHILD_RE.sub("", text)))


def _store_wins(value: str | None, stated: list[str]) -> str | None:
    """One store value replaces the model's; with several, the model may only pick one of them."""
    if len(stated) == 1:
        return stated[0]
    return value if value in stated else None


def _gender(value: str | None, facts: SiteFacts) -> str | None:
    """The gender to keep, from the model's answer and what the store says."""
    if facts.gender:
        return facts.gender if facts.gender in SINGLE_FIELDS["gender"] else None
    if {"womens", "mens"} <= set(facts.genders) and "kids" not in facts.genders:
        # The store sells it to both: the model may not narrow that. A name may.
        named = [g.lower() for g, pattern in ADULT_NAMES.items() if pattern.search(facts.name)]
        return named[0] if len(named) == 1 else "unisex"
    if facts.genders:
        return _store_wins(value, facts.genders)
    # "unisex" is what the model answers when it cannot tell, so it needs words.
    if value == "unisex" and not re.search(r"\bunisex\b|gender[- ]neutral", _all_text(facts)):
        return None
    return value


def apply_store_facts(tags: dict, facts: SiteFacts) -> dict:
    """Make the priority fields agree with what the store says. Changes and returns `tags`."""
    tags["gender"] = _gender(tags["gender"], facts)
    if facts.kids_sections:
        tags["kids_section"] = _store_wins(tags["kids_section"], facts.kids_sections)
    elif tags["gender"] != "kids" or (
        tags["kids_section"] and not _section_in_text(tags["kids_section"], facts)
    ):
        tags["kids_section"] = None
    stated = facts.size_ranges or _named_ranges(facts)
    if stated:
        tags["size_range"] = _store_wins(tags["size_range"], stated)
    elif tags["size_range"] and not _range_in_description(tags["size_range"], facts):
        tags["size_range"] = None
    return tags


def _note_dropped(dropped: list[tuple[str, str]] | None, name: str, value: object) -> None:
    """Record one value the model gave that is not kept. An empty answer is not a value."""
    if dropped is None or value is None or value == [] or value == {}:
        return
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = text.strip().lower()
    if text:
        dropped.append((name, text[:_MAX_DROPPED_CHARS]))


def validate(raw: object, facts: SiteFacts, dropped: list[tuple[str, str]] | None = None) -> dict:
    """Return the clean tag dict. Out-of-list values are dropped; site facts replace the model's.

    When `dropped` is given, each value of the model that is not in its list is added to it as
    (field, value). Raises ValueError when raw is not an object (the caller retries or skips)."""
    if not isinstance(raw, dict):
        raise ValueError("model output is not a JSON object")
    out: dict = {}
    for name, allowed in SINGLE_FIELDS.items():
        value = raw.get(name)
        out[name] = value.strip().lower() if isinstance(value, str) else None
        if out[name] not in allowed:
            out[name] = None
            if name != "category":  # judged below: it may hold the subcategory
                _note_dropped(dropped, name, raw.get(name))
    # A model often puts the subcategory in "category" or leaves "category" empty: derive it.
    raw_cat = raw.get("category")
    if (
        out["subcategory"] is None
        and isinstance(raw_cat, str)
        and raw_cat.strip().lower() in SUBCATEGORIES
    ):
        out["subcategory"] = raw_cat.strip().lower()
    if out["category"] is None and not (
        isinstance(raw_cat, str) and raw_cat.strip().lower() == out["subcategory"]
    ):
        _note_dropped(dropped, "category", raw_cat)
    if out["category"] is None and out["subcategory"] is not None:
        out["category"] = next(c for c, subs in CATEGORIES.items() if out["subcategory"] in subs)
    for name, allowed in LIST_FIELDS.items():
        values = raw.get(name)
        if not isinstance(values, list):
            _note_dropped(dropped, name, values)  # not a list: the whole value is lost
            values = []
        kept = set()
        for value in values:
            word = value.strip().lower() if isinstance(value, str) else None
            if word in allowed:
                kept.add(word)
            else:
                _note_dropped(dropped, name, value)
        out[name] = sorted(kept)
    # Site facts win. A site value that maps to no word leaves the field empty, not the model's.
    if facts.colour_name:
        out["colour_family"] = colour_family(facts.colour_name)
    if facts.material:
        out["material"] = material_family(facts.material)
    apply_store_facts(out, facts)
    terms = raw.get("search_terms")
    terms = terms if isinstance(terms, list) else []
    seen: list[str] = []
    for t in terms:
        if isinstance(t, str) and t.strip() and t.strip().lower() not in seen:
            seen.append(t.strip().lower())
    out["search_terms"] = seen[:_MAX_TERMS]
    return out


def merge_priority(
    tags: dict, raw: object, facts: SiteFacts, dropped: list[tuple[str, str]] | None = None
) -> dict:
    """Fill the empty priority fields of `tags` from the answer to the second question."""
    if not isinstance(raw, dict):
        return tags
    merged = dict(tags)
    for name in PRIORITY_FIELDS:
        if merged[name] is not None:
            continue
        value = raw.get(name)
        word = value.strip().lower() if isinstance(value, str) else None
        if word in SINGLE_FIELDS[name]:
            merged[name] = word
        else:
            _note_dropped(dropped, name, value)
    return apply_store_facts(merged, facts)


def missing_fields(tags: dict) -> list[str]:
    """Filter fields that came back empty; a retry with thinking on is worth it when many are."""
    return [k for k in SINGLE_FIELDS if tags.get(k) is None]
