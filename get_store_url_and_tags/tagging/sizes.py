"""Normalize a store's size label into a size system and a value.

Systems: letter (XXS to 6X, and tall or petite letters such as "LT" or "SP"), numeric (00 to 40,
and W sizes), waist (inches), shoe-women, shoe-men, shoe-kids, kids (4 to 20), toddler (2T to 5T),
baby (months) and one-size. Values are never converted between systems.

A ".0" is dropped from a number. A shoe's width is not part of its value. The number in front of
"XL" counts the X's: "1XL" is XL, as "2XL" is XXL. A label that joins two letter sizes, such as
"XS/S", has both values.
"""

import re
from collections.abc import Iterable

from ..models.product import Product

_BOTTOM_TAGS = {"Jeans", "Bottoms", "Shorts", "Skirts"}
# A bare number this large on a bottom is a waist in inches, not a dress size.
_SMALLEST_WAIST = 23
# "3.5M/5W": one shoe in its men's and its women's number.
_UNISEX_SHOE = re.compile(r"\d{1,2}(?:\.5)? ?m ?/ ?\d{1,2}(?:\.5)? ?w")
# Stores whose "C" is not the child size that "1C" normally is: Steve Madden's size chart runs from
# 13 on to youth 1 to 7, and it labels all of them "C".
_C_ON_EVERY_KIDS_SHOE = {"SteveMadden"}
# A store's own words for its one size. Each of these is the only choice in the size picker of its
# product page.
_STORE_ONE_SIZE = {"BrandyMelville": {"oversized fit", "regular fit", "cropped fit"}}
_ONE_SIZE = {"one size", "onesize", "os", "o/s", "osfa", "one size fits all"}
_WORDS = {
    "extra extra small": "XXS",
    "xx small": "XXS",
    "extra small": "XS",
    "x small": "XS",
    "small": "S",
    "medium": "M",
    "large": "L",
    "extra large": "XL",
    "x large": "XL",
    "extra extra large": "XXL",
    "xx large": "XXL",
    "xxx large": "3XL",
}
_LETTERS = {
    **{v: v for v in ("XXS", "XS", "S", "M", "L", "XL", "XXL", "3XL", "4XL", "5XL", "6XL")},
    **{v: v for v in ("0X", "1X", "2X", "3X", "4X", "5X", "6X")},
    **{v: v for v in ("ST", "MT", "LT", "XLT", "XXLT", "3XLT", "4XLT", "5XLT", "6XLT")},
    **{v: v for v in ("XXSP", "XSP", "SP", "MP", "LP", "XLP")},
    "1XL": "XL",
    "1XLT": "XLT",
    "2XL": "XXL",
    "XXXL": "3XL",
    "XXXXL": "4XL",
    "2XLT": "XXLT",
}


# Shopify names the one variant of a product without options "Default Title". It is not a size.
_NOT_SIZES = {"default title"}


def _letter(text: str) -> str | None:
    """The letter value of a lower-case label, or None."""
    return _WORDS.get(text.replace("-", " ")) or _LETTERS.get(text.upper().replace(" ", ""))


def _without_point_zero(label: str) -> str:
    return re.sub(r"(?<=\d)\.0(?!\d)", "", label)


def normalize_size(
    label: str,
    gender: str | None = None,
    shoe: bool = False,
    waist: bool = False,
    store: str | None = None,
) -> tuple[str, str] | None:
    """(system, value) for a label, or None when the label is not known.

    ``gender`` is "womens", "mens" or "kids". Set ``shoe`` for footwear and ``waist`` for bottoms
    sold by waist inches, because a bare number does not say which it is. ``store`` is for labels that
    a store uses in its own way."""
    text = _without_point_zero(" ".join(label.strip().lower().split()))
    if text in _ONE_SIZE or text in _STORE_ONE_SIZE.get(store or "", ()):
        return ("one-size", "one-size")
    if text.startswith("shoe "):
        text, shoe = text.removeprefix("shoe "), True
    if _UNISEX_SHOE.fullmatch(text):
        marked = dict((mark, number) for number, mark in re.findall(r"([\d.]+) ?([mw])", text))
        wanted = {"womens": "w", "mens": "m"}.get(gender or "")
        if wanted is None:
            return None
        return ("shoe-women" if wanted == "w" else "shoe-men", marked[wanted])
    if shoe:
        return _shoe(text, gender, store)
    if re.fullmatch(r"[2-5]t", text):
        return ("toddler", text.upper())
    if text in ("nb", "newborn"):
        return ("baby", "NB")
    baby = re.fullmatch(r"(\d{1,2}(?: ?- ?\d{1,2})?) ?(?:m|mo|mos|months?)", text)
    if baby:
        return ("baby", baby[1].replace(" ", "") + "M")
    letter = _letter(text)
    if letter:
        return ("letter", letter)
    inches = re.fullmatch(r"w? ?(\d{2}) ?w? ?(?:x|/) ?l? ?(\d{2}) ?l?", text)
    if inches:
        return ("waist", f"{inches[1]}x{inches[2]}")
    inches = re.fullmatch(r"w ?(\d{2})", text)
    if inches:
        return ("waist", inches[1])
    number = re.fullmatch(r"(?:size |us )?(00|\d{1,2})(w?)", text)
    if number and int(number[1]) <= 40:
        value, wide = number[1], number[2].upper()
        if waist and not wide:
            return ("waist", value)
        if gender == "kids" and not wide and 4 <= int(value) <= 20:
            return ("kids", value)
        return ("numeric", value + wide)
    return None


def _shoe(text: str, gender: str | None, store: str | None) -> tuple[str, str] | None:
    # "T" is a toddler's shoe. Stores write the same sizes without it, so the value has no mark.
    kids = re.fullmatch(r"(\d{1,2}(?:\.5)?) ?([cty])", text)
    if kids:
        number, mark = kids[1], kids[2]
        plain = mark == "t" or (mark == "c" and store in _C_ON_EVERY_KIDS_SHOE)
        return ("shoe-kids", number if plain else number + mark.upper())
    # "M 9 / W 10.5": take the number of the product's gender.
    marked = {
        ("womens" if mark.startswith("w") else "mens"): number
        for mark, number in re.findall(
            r"\b(women'?s|womens|men'?s|mens|w|m) ?(\d{1,2}(?:\.5)?)", text
        )
    }
    if marked:
        if gender not in marked and len(marked) > 1:
            return None
        key = gender if gender in marked else next(iter(marked))
        return ("shoe-women" if key == "womens" else "shoe-men", marked[key])
    # A "W" after the number is a wide shoe.
    number = re.fullmatch(r"(?:us )?(\d{1,2}(?:\.5)?) ?w?", text)
    system = {"womens": "shoe-women", "mens": "shoe-men", "kids": "shoe-kids"}.get(gender or "")
    return (system, number[1]) if number and system else None


def _normalize_label(
    label: str, gender: str | None, shoe: bool, waist: bool, store: str
) -> list[tuple[str, str]]:
    """Every (system, value) of a label: two for a combined letter label, none when not known."""
    known = normalize_size(label, gender, shoe=shoe, waist=waist, store=store)
    if known:
        return [known]
    parts = [_letter(" ".join(part.split()).lower()) for part in label.split("/")]
    if shoe or len(parts) != 2:
        return []
    first, second = parts
    return [("letter", first), ("letter", second)] if first and second else []


def merge_sizes(pairs: Iterable[tuple[str, bool | None]]) -> list[dict]:
    """One {"label", "in_stock"} per label, in first-seen order. A label is in stock when any of
    its entries is, sold out when all are, and not known (None) otherwise."""
    states: dict[str, list[bool | None]] = {}
    for label, in_stock in pairs:
        clean = " ".join(label.split())
        if clean and clean.lower() not in _NOT_SIZES:
            states.setdefault(clean, []).append(in_stock)
    return [
        {"label": label, "in_stock": True if True in seen else None if None in seen else False}
        for label, seen in states.items()
    ]


def normalized_sizes(product: Product) -> list[dict]:
    """The product's sizes with "system" and "value" read from each label (None when the label is
    not known). A combined label such as "XS/S" gives one entry for each of its two values, with
    the same label and stock. The product's gender and category tags say what a bare number means.
    A second call gives the same result."""
    tags = set(product.tags)
    gender = "kids" if "Kids" in tags else None
    if gender is None and len(tags & {"Womens", "Mens"}) == 1:
        gender = "womens" if "Womens" in tags else "mens"
    result = []
    for size in product.sizes:
        label = _without_point_zero(size["label"])
        number = re.fullmatch(r"\s*(\d{2})\s*", label)
        waist = (
            number is not None and bool(tags & _BOTTOM_TAGS) and int(number[1]) >= _SMALLEST_WAIST
        )
        known = _normalize_label(label, gender, "Shoes" in tags, waist, product.store)
        pairs: list[tuple[str | None, str | None]] = [*known] or [(None, None)]
        for system, value in pairs:
            entry = {**size, "system": system, "value": value}
            if entry not in result:
                result.append(entry)
    return result
