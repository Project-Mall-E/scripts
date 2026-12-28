"""Fixed word lists for the filter fields, the colour-family map and the validator.

A value the model returns that is not in its list is dropped. Add a word here only.
"""

from dataclasses import dataclass, field

from ..tagging.size_ranges import SIZE_RANGES

ENRICHMENT_VERSION = 2  # saved with each result; a change does not make a product due again

CATEGORIES: dict[str, list[str]] = {
    "tops": [
        "t-shirt",
        "shirt",
        "blouse",
        "tank",
        "sweater",
        "hoodie",
        "sweatshirt",
        "bodysuit",
        "polo",
        "cardigan",
    ],
    "bottoms": ["jeans", "pants", "shorts", "skirt", "leggings", "joggers"],
    "dresses": ["dress", "jumpsuit", "romper"],
    "outerwear": ["jacket", "coat", "vest", "blazer"],
    "activewear": ["sports bra", "active top", "active bottoms"],
    "swimwear": ["swim top", "swim bottoms", "one-piece swimsuit"],
    "underwear": ["bra", "underwear", "lounge", "sleepwear"],
    "accessories": ["hat", "scarf", "belt", "bag", "socks", "jewelry"],
    "shoes": ["sneakers", "boots", "sandals", "heels", "flats"],
}
SUBCATEGORIES = sorted({s for subs in CATEGORIES.values() for s in subs})
GENDERS = ["womens", "mens", "kids", "unisex"]
KIDS_SECTIONS = ["girls", "boys", "toddler", "baby"]
# The labels that decide if a person can wear the product: asked first, and asked again.
PRIORITY_FIELDS = ("gender", "kids_section", "size_range")
COLOUR_FAMILIES = [
    "black", "white", "grey", "beige", "brown", "red", "orange", "yellow", "green",
    "blue", "purple", "pink", "multi",
]  # fmt: skip
PATTERNS = [
    "solid",
    "striped",
    "plaid",
    "floral",
    "graphic",
    "animal print",
    "polka dot",
    "camo",
    "tie-dye",
    "other",
]
MATERIALS = [
    "cotton",
    "denim",
    "linen",
    "wool",
    "cashmere",
    "silk",
    "polyester",
    "nylon",
    "leather",
    "knit",
    "fleece",
    "viscose",
    "blend",
    "other",
]
FITS = [
    "slim",
    "regular",
    "relaxed",
    "oversized",
    "cropped",
    "tailored",
    "straight",
    "wide leg",
    "skinny",
]
SLEEVES = ["sleeveless", "short", "three-quarter", "long", "none"]
NECKLINES = [
    "crew",
    "v-neck",
    "scoop",
    "square",
    "collar",
    "turtleneck",
    "hooded",
    "off-shoulder",
    "halter",
    "none",
]
OCCASIONS = ["casual", "work", "party", "active", "lounge", "formal", "beach", "outdoor"]
SEASONS = ["spring", "summer", "fall", "winter", "all-season"]

# Fields with one value / fields with a list of values, each checked against its word list.
SINGLE_FIELDS: dict[str, list[str]] = {
    "gender": GENDERS,
    "kids_section": KIDS_SECTIONS,
    "size_range": list(SIZE_RANGES),
    "category": list(CATEGORIES),
    "subcategory": SUBCATEGORIES,
    "colour_family": COLOUR_FAMILIES,
    "pattern": PATTERNS,
    "material": MATERIALS,
    "fit": FITS,
    "sleeve": SLEEVES,
    "neckline": NECKLINES,
}
LIST_FIELDS: dict[str, list[str]] = {"occasion": OCCASIONS, "season": SEASONS}

# Store colour words to a colour family. First match in the name wins; longer words first.
_COLOUR_WORDS: dict[str, str] = {
    "black": "black", "onyx": "black", "charcoal": "grey", "white": "white", "ivory": "white",
    "cream": "beige", "grey": "grey", "gray": "grey", "silver": "grey", "heather": "grey",
    "beige": "beige", "tan": "beige", "khaki": "beige", "sand": "beige", "stone": "beige",
    "oatmeal": "beige", "brown": "brown", "chocolate": "brown", "camel": "brown", "mocha": "brown",
    "red": "red", "burgundy": "red", "maroon": "red", "wine": "red", "orange": "orange",
    "rust": "orange", "yellow": "yellow", "gold": "yellow", "mustard": "yellow",
    "green": "green", "olive": "green", "sage": "green", "emerald": "green", "mint": "green",
    "navy": "blue", "blue": "blue", "teal": "blue", "denim": "blue", "indigo": "blue",
    "purple": "purple", "lavender": "purple", "lilac": "purple", "violet": "purple",
    "pink": "pink", "rose": "pink", "blush": "pink", "fuchsia": "pink",
    "multi": "multi", "print": "multi",
}  # fmt: skip

_MATERIAL_WORDS: dict[str, str] = {
    "cotton": "cotton", "denim": "denim", "linen": "linen", "wool": "wool", "cashmere": "cashmere",
    "silk": "silk", "polyester": "polyester", "nylon": "nylon", "leather": "leather",
    "fleece": "fleece", "viscose": "viscose", "rayon": "viscose", "knit": "knit",
}  # fmt: skip


def colour_family(name: str | None) -> str | None:
    """Map a store colour name ("Kenya Green") to a family ("green"), or None when unknown."""
    if not name:
        return None
    words = name.lower().replace("-", " ").replace("/", " ").split()
    for word in words[::-1]:  # the last word is usually the base colour ("Kenya Green")
        if word in _COLOUR_WORDS:
            return _COLOUR_WORDS[word]
    return None


def material_family(text: str | None) -> str | None:
    """Map a store material string ("98% Cotton, 2% Elastane") to the first listed family."""
    if not text:
        return None
    low = text.lower()
    hits = [(low.find(w), v) for w, v in _MATERIAL_WORDS.items() if w in low]
    return min(hits)[1] if hits else "other"


@dataclass
class SiteFacts:
    """What the store itself says. These win over the model."""

    name: str
    description: str | None = None
    colour_name: str | None = None
    material: str | None = None
    gender: str | None = None  # set only when the store gives exactly one
    image_urls: list[str] = field(default_factory=list)
    store: str | None = None
    category_pages: list[str] = field(default_factory=list)
    genders: list[str] = field(default_factory=list)
    kids_sections: list[str] = field(default_factory=list)
    size_ranges: list[str] = field(default_factory=list)
