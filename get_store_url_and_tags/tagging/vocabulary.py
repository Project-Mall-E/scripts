"""The one table of tag keywords.

TAG_VOCABULARY drives both the extractor (find keywords in URLs and text) and the
normalizer (map a keyword to its canonical tag). Add or change a keyword here only.
Keywords match whole words, so a hyphen is not part of a keyword (URL hyphens are turned
into spaces before matching).

Reviewed broad keywords: new, top, her and work stay (each is a real navigation word:
"/new", "crop top", "shop for her", "work"). "short" and "hot" were dropped: "short" matched
"short sleeve" and put Shorts on tops, and "hot" matched "hot deals" and "hot pink".
"""

TAG_VOCABULARY: dict[str, dict[str, list[str]]] = {
    "gender": {
        "Womens": [
            "women",
            "womens",
            "woman",
            "womans",
            "aerie",
            "aritzia",
            "ladies",
            "lady",
            "female",
            "her",
        ],
        "Mens": ["men", "mens", "man", "mans", "guys", "guy", "male", "him"],
        "Kids": [
            "kids",
            "kid",
            "children",
            "child",
            "youth",
            "junior",
            "juniors",
            "boys",
            "girls",
            "baby",
            "babies",
            "toddler",
            "toddlers",
            "infant",
            "infants",
        ],
        "Unisex": ["unisex", "all-gender", "gender-neutral"],
    },
    "category": {
        "Tops": [
            "tops",
            "top",
            "shirts",
            "shirt",
            "blouses",
            "blouse",
            "bodysuits",
            "bodysuit",
            "corsets",
            "corset",
        ],
        "T-Shirts": ["t-shirts", "t-shirt", "tshirts", "tshirt", "tees", "tee"],
        "Bottoms": [
            "bottoms",
            "bottom",
            "pants",
            "pant",
            "trousers",
            "trouser",
            "sweatpants",
            "leggings",
        ],
        "Jeans": ["jeans", "jean", "denim"],
        "Shorts": ["shorts"],
        "Skirts": ["skirts", "skirt"],
        "Dresses": [
            "dresses",
            "dress",
            "gowns",
            "gown",
            "frocks",
            "frock",
            "rompers",
            "romper",
            "jumpsuits",
            "jumpsuit",
        ],
        "Outerwear": [
            "outerwear",
            "jackets",
            "jacket",
            "coats",
            "coat",
            "blazers",
            "blazer",
            "parkas",
            "parka",
        ],
        "Sweaters": [
            "sweaters",
            "sweater",
            "jumpers",
            "jumper",
            "pullovers",
            "pullover",
            "cardigans",
            "cardigan",
            "hoodies",
            "hoodie",
            "sweatshirts",
            "sweatshirt",
        ],
        "Activewear": [
            "activewear",
            "athletic",
            "athletics",
            "sport",
            "sports",
            "workout",
            "gym",
            "fitness",
            "athleisure",
        ],
        "Swimwear": [
            "swimwear",
            "swim",
            "swimsuits",
            "swimsuit",
            "bikini",
            "bikinis",
            "boardshorts",
            "cover-ups",
            "cover ups",
        ],
        "Underwear": [
            "underwear",
            "intimates",
            "lingerie",
            "bras",
            "bra",
            "bralettes",
            "bralette",
            "panties",
            "boxers",
            "briefs",
        ],
        "Sleepwear": [
            "sleepwear",
            "pajamas",
            "pyjamas",
            "loungewear",
            "nightwear",
            "robes",
            "robe",
        ],
        "Suits": ["suits", "suit", "suiting"],
        "Shoes": [
            "shoes",
            "shoe",
            "footwear",
            "sneakers",
            "sneaker",
            "boots",
            "boot",
            "sandals",
            "sandal",
            "heels",
            "flats",
            "loafers",
        ],
        "Accessories": [
            "accessories",
            "accessory",
            "acc",
            "accs",
            "belts",
            "belt",
            "hats",
            "hat",
            "scarves",
            "scarf",
            "gloves",
            "sunglasses",
            "watches",
            "jewelry",
            "jewellery",
        ],
        "Bags": [
            "bags",
            "bag",
            "purses",
            "purse",
            "handbags",
            "handbag",
            "totes",
            "tote",
            "backpacks",
            "backpack",
            "wallets",
            "wallet",
            "clutches",
            "clutch",
        ],
    },
    "occasion": {
        "New Arrivals": [
            "new-arrivals",
            "new arrivals",
            "newarrivals",
            "new",
            "just-in",
            "just in",
            "whats-new",
            "what's new",
            "latest",
            "fresh-picks",
        ],
        "Sale": [
            "sale",
            "sales",
            "clearance",
            "discount",
            "discounts",
            "outlet",
            "reduced",
            "markdown",
            "markdowns",
            "promo",
            "deals",
        ],
        "Trending": [
            "trending",
            "trend",
            "trends",
            "popular",
            "best-sellers",
            "bestsellers",
            "best sellers",
            "top-rated",
            "favorites",
            "favourites",
        ],
        "Workwear": ["workwear", "work", "office", "professional", "business", "career"],
        "Casual": ["casual", "everyday", "basics", "essentials"],
        "Formal": ["formal", "dressy", "evening", "occasion", "party", "wedding", "prom"],
        "Vacation": ["vacation", "resort", "travel", "holiday", "beach", "cruise"],
    },
}

# "dress" here says how formal the garment is: dress pants and dress shirts are not dresses.
# The words are read as plain "pants" and "shirts".
DRESS_AS_ADJECTIVE = r"\bdress[-_/\s]+(?=(?:pants?|shirts?)(?:[-_/\s]|$))"

# "swim suit" and "bathing suit" are swimwear written as two words, not suits.
SPLIT_SWIMSUIT = r"\b(?:swim|bathing)[-_/\s]+(?=suits?(?:[-_/\s]|$))"

# Words the normalizer accepts for a canonical tag but the extractor must not search for,
# because they are too short or ambiguous inside page text (a lone "m" or "w" is a size).
NORMALIZE_ONLY: dict[str, list[str]] = {
    "Womens": ["w"],
    "Mens": ["m"],
    "Unisex": ["genderless"],
    "T-Shirts": ["t shirt", "t shirts"],
    "Jeans": ["denims"],
}


def build_synonyms() -> dict[str, list[str]]:
    """Canonical tag -> every word that normalizes to it (keywords plus NORMALIZE_ONLY)."""
    synonyms: dict[str, list[str]] = {}
    for tags in TAG_VOCABULARY.values():
        for canonical, keywords in tags.items():
            synonyms[canonical] = [*keywords, *NORMALIZE_ONLY.get(canonical, [])]
    return synonyms
