"""Size ranges of a product: which shoppers a store makes it for.

A range comes only from what the store says: the address of a category page, the product name, or
the sizes in stock. No value means "not known"; it does not mean ``standard``.
"""

import re
from urllib.parse import unquote, urlsplit

from ..models.product import Product
from .normalizer import TagNormalizer
from .sizes import normalized_sizes
from .vocabulary import TAG_VOCABULARY

SIZE_RANGES = ("standard", "plus", "petite", "tall", "big-tall", "maternity")

# Things that are not clothes in a size range: a "Tall Boot" or a "Petite Claw Clip" describes
# the thing itself.
_NOT_CLOTHES = re.compile(
    r"\b(?:boots?|booties|shoes?|sneakers?|sandals?|socks?|bags?|totes?|wallets?|clips?|claws?|"
    r"scrunchies?|barrettes?|headbands?|hats?|caps?|earrings?|hoops?|studs?|necklaces?|rings?|"
    r"bracelets?|pendants?|charms?|chains?|candles?|bottles?|tumblers?|glass|vases?)\b"
)
# "Petite" before one of these is a brand or a pattern, not a size range.
_PETITE_NOT_SIZE = r"(?!\s+(?:plume|floral|flowers?|dots?|polka|stripes?|hearts?|prints?|bows?)\b)"

_BIG_TALL = r"\bbig\s*(?:&|and|\+)?\s*tall\b"
_MATERNITY = r"\bmaternity\b"

# Words in the path of a category page, with hyphens read as spaces.
PAGE_RULES: dict[str, str] = {
    "plus": r"\bplus sizes?\b|(?:^|/)(?:wom[ae]ns? )?plus(?:/|$)",
    "petite": r"\bpetites?\b" + _PETITE_NOT_SIZE,
    "tall": r"\btall\b",
    "big-tall": _BIG_TALL,
    "maternity": _MATERNITY,
}

# A range word counts only at its place in the name. A bare "Plus" never counts ("Air Max Plus").
# The end of a name is the end of the text before a " - Colour" suffix, or of the whole name.
_START = r"^(?:(?:wom[ae]n'?s|men'?s)\s+)?"
NAME_RULES: dict[str, str] = {
    "plus": r"\bplus[- ]size\b",
    "petite": rf"{_START}petite\b{_PETITE_NOT_SIZE}|\bpetite\)?$",
    "tall": rf"{_START}tall\b|\btall\)?$|\btall\s+(?:leggings?|joggers?|sweatpants|pants?|jeans?)\b",
    "big-tall": _BIG_TALL,
    "maternity": _MATERNITY,
}

# A store's own words, added to the rules above. "Curve" is a plus range at Princess Polly, but
# "Curve Love" at Abercrombie is a cut.
STORE_PAGE_RULES: dict[str, dict[str, str]] = {"PrincessPolly": {"plus": r"\bcurve\b"}}
STORE_NAME_RULES: dict[str, dict[str, str]] = {
    "PrincessPolly": {"plus": r"\bcurve\)?$"},
    "Skims": {"petite": r"\bpetite\b"},  # "SOFT LOUNGE petite long slip dress"
}

# When the sizes in stock put a product in a range, by gender tag. "letter" holds the normalized
# letter values that count (see tagging/sizes.py); "numeric_suffix" counts numeric sizes such as
# "18W". Women: 1X or larger, or a W size. Men: 3XL or larger, or a tall size. Sizes are not
# converted between systems, so a women's XXL does not count.
SIZE_LIMITS: dict[str, dict] = {
    "Womens": {
        "range": "plus",
        "letter": {"1X", "2X", "3X", "4X", "5X", "6X"},
        "numeric_suffix": "W",
    },
    "Mens": {
        "range": "big-tall",
        "letter": {
            *("3XL", "4XL", "5XL", "6XL", "3X", "4X", "5X", "6X"),
            *("ST", "MT", "LT", "XLT", "XXLT", "3XLT", "4XLT", "5XLT", "6XLT"),
        },
        "numeric_suffix": None,
    },
}


def ordered(ranges) -> list[str]:
    """The ranges once each, in the order of SIZE_RANGES. "big-tall" includes tall."""
    return [r for r in SIZE_RANGES if r in ranges]


def _match(text: str, rules: dict[str, str], extra: dict[str, str]) -> set[str]:
    found = {r for r, pattern in rules.items() if re.search(pattern, text)}
    found |= {r for r, pattern in extra.items() if re.search(pattern, text)}
    if "big-tall" in found:
        found.discard("tall")
    return found


def is_range_only_page(store: str, url: str) -> bool:
    """True for a page named for a size range and nothing else, such as /collections/petite or
    /collections/princess-polly-curve. A trend page such as /collections/curve-halloween is not."""
    name = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1].lower().replace("-", "")
    return name.replace(store.lower(), "") in {"curve", "petite", "tall", "maternitywear"}


def page_size_ranges(store: str, url: str) -> list[str]:
    """The ranges that the address of a category page names."""
    path = unquote(urlsplit(url).path).lower().replace("-", " ").replace("_", " ").rstrip("/")
    found = _match(path, PAGE_RULES, STORE_PAGE_RULES.get(store, {}))
    if _NOT_CLOTHES.search(path):
        found -= {"petite", "tall"}
    return ordered(found)


def name_size_ranges(store: str, name: str) -> list[str]:
    """The ranges that a product name states."""
    text = " ".join(name.lower().replace("’", "'").split())
    found: set[str] = set()
    for part in {text, text.split(" - ")[0]}:
        found |= _match(part, NAME_RULES, STORE_NAME_RULES.get(store, {}))
    if _NOT_CLOTHES.search(text):
        found -= {"petite", "tall"}
    return ordered(found)


def sizes_size_ranges(sizes: list[dict], tags: list[str]) -> list[str]:
    """The ranges that the sizes in stock give an adult product (see SIZE_LIMITS)."""
    if "Kids" in tags:
        return []
    found = set()
    for gender, limit in SIZE_LIMITS.items():
        if gender not in tags:
            continue
        for size in sizes:
            value = size.get("value") or ""
            suffix = limit["numeric_suffix"]
            if size.get("in_stock") is True and (
                (size.get("system") == "letter" and value in limit["letter"])
                or (size.get("system") == "numeric" and suffix and value.endswith(suffix))
            ):
                found.add(limit["range"])
    return ordered(found)


# The garment words of a product name, by clothing type. The tag words for page addresses also
# hold fabrics and cuts ("Denim Jacket", "Fleece Joggers", "Boot-Cut Jeans"), so they do not fit.
_GARMENTS: dict[str, str] = {
    "T-Shirts": r"t-shirts?|tees?",
    "Tops": r"tops?|shirts?|blouses?|bodysuits?|corsets?|polos?|jerseys?|tanks?|camis?|tunics?"
    r"|henleys?|singlets?",
    "Bottoms": r"pants?|trousers?|leggings?|joggers?|sweatpants|tights|capris?|overalls?",
    "Jeans": r"jeans?",
    "Shorts": r"shorts?(?![- ]sleeve)|jorts",
    "Skirts": r"skirts?|skorts?",
    "Dresses": r"dress(?:es)?|gowns?|rompers?|jumpsuits?|playsuits?|catsuits?",
    "Outerwear": r"jackets?|coats?|blazers?|parkas?|puffers?|vests?|trench",
    "Sweaters": r"sweaters?|jumpers?|pullovers?|cardigans?|hoodies?|sweatshirts?",
    "Swimwear": r"swimsuits?|bikinis?",
    "Underwear": r"bras?|bralettes?|panty|panties|boxers?|briefs?|thongs?",
    "Sleepwear": r"pajamas?",
    "Sets": r"sets?",
}
_GARMENT = re.compile(
    "|".join(rf"(?P<t{n}>\b(?:{words})\b)" for n, words in enumerate(_GARMENTS.values()))
)


def name_types(name: str) -> list[str]:
    """The clothing types that a product name states: that of its last garment word, so that
    "T-Shirt Mini Dress" is a dress. Swim and sports bra words add their own type."""
    text = " ".join(name.lower().split())
    # "Pant in wool flannel", "Pant Set for Women": the garment comes before these words.
    matches = list(_GARMENT.finditer(re.split(r" (?:in|with|for) ", text)[0]))
    if not matches:
        return []
    found = [list(_GARMENTS)[int(str(matches[-1].lastgroup)[1:])]]
    if re.search(r"\b(?:swim|bikinis?)\b", text):
        found.append("Swimwear")
    if re.search(r"\bsports? bras?\b", text):
        found.append("Activewear")
    return found


def add_name_types(products: list[Product], store: str, url: str, page_tags: list[str]) -> None:
    """On a size range page that names no clothing type, such as /collections/petite, give each
    product the types that its name states. A name that states none gets none."""
    if set(TAG_VOCABULARY["category"]) & set(page_tags) or not page_size_ranges(store, url):
        return
    normalizer = TagNormalizer()
    for product in products:
        found = name_types(product.item_name or "")
        if not found:
            continue
        product.tags = normalizer.normalize([*product.tags, *found])
        product.categories = [
            {**c, "tags": normalizer.normalize([*(c.get("tags") or []), *found])}
            for c in product.categories
        ]


def apply_size_ranges(products: list[Product]) -> None:
    """Normalize the sizes of each product, then set its ranges from its name and sizes, and those
    of each of its category pages from the page address. A second call gives the same result."""
    for product in products:
        product.sizes = normalized_sizes(product)
        product.size_ranges = name_size_ranges(product.store, product.item_name or "")
        product.sized_ranges = sizes_size_ranges(product.sizes, product.tags)
        # New dicts: a merged product shares its category entries with the products as scraped.
        product.categories = [_with_page_ranges(product.store, c) for c in product.categories]


def _with_page_ranges(store: str, category: dict) -> dict:
    ranges = page_size_ranges(store, category.get("url") or "")
    return {**category, "size_ranges": ranges} if ranges else category
