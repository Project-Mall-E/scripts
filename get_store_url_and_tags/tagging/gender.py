"""The gender of a scraped product, from its category pages, its name and its store.

The pages win. A name that clearly says the product is for children overrides an adult page.
When neither the pages nor the name give a gender, the store's `default_gender` is used.
A children's product keeps "Kids" and also gets the sections that its pages and name give.
"""

import re

from ..models import Product
from .rules import NOT_A_CHILD_RE

ADULT_GENDERS = ("Womens", "Mens", "Unisex")
GENDERS = frozenset({*ADULT_GENDERS, "Kids"})


def _any(*patterns: str) -> re.Pattern:
    return re.compile("|".join(patterns), re.IGNORECASE)


# Stricter than the page words: "girls", "boys", "kid" and "baby" alone are often part of an
# adult product's name ("Beach Boys", "kid mohair", "baby rib").
_CHILD_NAME = _any(
    r"^\s*(?:kids|boys['’]|girls['’])(?![a-z])",
    r"\bkid(?:s['’]|['’]s)",
    r"\b(?:big|little) kids\b",
    r"\b(?:toddlers?|infants?|newborn)\b",
    r"\((?:girls|boys)['’]?\)",
    r"\((?:child|youth|baby)[/)]",
    r"\bfor (?:kids|boys|girls|baby)(?: & (?:baby|toddler))?\s*$",
)
_ADULT_NAMES = {
    "Womens": _any(r"\bwomen['’]?s\b", r"\bfor women\b"),
    "Mens": _any(r"\bmen['’]?s\b", r"\bfor men\b"),
    "Unisex": _any(r"\bunisex\b"),
}


def _section(word: str) -> re.Pattern:
    return _any(
        rf"\b{word}s['’]",
        rf"\b{word}['’]s\b",
        rf"\({word}s\b",
        rf"\bfor {word}s\b",
        rf"\b(?:toddler|baby) {word}s?\b",
    )


_SECTION_NAMES = {
    "Girls": _section("girl"),
    "Boys": _section("boy"),
    "Toddler": _any(r"\btoddlers?\b"),
    "Baby": _any(r"\b(?:baby|babies|infants?|newborn)\b"),
}


def apply_gender(product: Product, default_gender: str | None = None) -> None:
    """Set the gender and section tags on the product and on each of its category pages.

    Gives new lists and page dicts: the merge shares them with the scraped products, which the
    next save merges again."""
    name = NOT_A_CHILD_RE.sub("", product.item_name or "")
    tags = set(product.tags).union(*(c.get("tags") or [] for c in product.categories))
    drop: set[str] = set()
    add: list[str] = []
    if _CHILD_NAME.search(name):
        drop.update(ADULT_GENDERS)
        add.append("Kids")
    elif not GENDERS & tags:
        add += [g for g, pattern in _ADULT_NAMES.items() if pattern.search(name)]
        if not add and default_gender:
            add.append(default_gender)
    if "Kids" in tags or "Kids" in add:
        add += [s for s, pattern in _SECTION_NAMES.items() if pattern.search(name)]

    def fixed(old: list) -> list:
        kept = [t for t in old if t not in drop]
        return kept + [t for t in add if t not in kept]

    product.tags = fixed(product.tags)
    product.categories = [{**c, "tags": fixed(c.get("tags") or [])} for c in product.categories]
