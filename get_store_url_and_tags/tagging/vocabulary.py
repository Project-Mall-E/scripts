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
            "maternity",
            "petites",
            "lady",
            "female",
            "her",
        ],
        "Mens": [
            "men",
            "mens",
            "man",
            "mans",
            "guys",
            "guy",
            "male",
            "him",
            "big and tall",
            "big-and-tall",
        ],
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
            "newborn",
        ],
        "Unisex": ["unisex", "all-gender", "gender-neutral"],
    },
    # The part of the children's section. Only kept beside "Kids" (see rules.py).
    "section": {
        "Girls": ["girls"],
        "Boys": ["boys"],
        "Toddler": ["toddler", "toddlers"],
        "Baby": ["baby", "babies", "infant", "infants", "newborn"],
    },
    "category": {
        "Tops": [
            "button downs",
            "button ups",
            "undershirts",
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
            "polos",
            "jerseys",
            "polo",
            "jersey",
            "tank",
            "tanks",
            "cami",
            "camis",
            "tunic",
            "tunics",
            "henley",
            "henleys",
            "flannel",
            "flannels",
            "thermal",
            "thermals",
        ],
        "T-Shirts": ["t-shirts", "t-shirt", "tshirts", "tshirt", "tees", "tee"],
        "Bottoms": [
            "bottoms",
            "bottom",
            "pants",
            "pant",
            "trousers",
            "trouser",
            "chinos",
            "sweatpants",
            "leggings",
            "jogger",
            "joggers",
            "tights",
            "capri",
            "capris",
            "overall",
            "overalls",
        ],
        "Jeans": ["jeans", "jean", "denim"],
        "Shorts": ["shorts"],
        "Skirts": [
            "skirts",
            "skirt",
            "skort",
            "skorts",
        ],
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
            "puffers",
            "puffer",
            "vests",
            "vest",
            "trench",
            "trenches",
            "fleece",
            "fleeces",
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
            "knitwear",
            "sweats",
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
            "thongs",
            "hipsters",
            "shapewear",
        ],
        "Sleepwear": [
            "sleepwear",
            "pajamas",
            "pajama",
            "pyjamas",
            "loungewear",
            "nightwear",
            "robes",
            "robe",
            "sleep",
            "lounge",
            "lounges",
            "onesie",
            "onesies",
        ],
        "Suits": ["suits", "suit", "suiting"],
        # "set" alone is too broad (gift sets, "set of 3").
        "Sets": [
            "apparel packs",
            "tracksuits",
            "tracksuit",
            "matching sets",
            "matching set",
            "sweat sets",
            "sweat set",
            "coordinated sets",
            "coordinated set",
        ],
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
            "moccasins",
            "moccasin",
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
            "sock",
            "socks",
            "hosiery",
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
        "Casual": ["casual", "everyday", "basics", "essentials", "surfer logo"],
        "Formal": ["formal", "dressy", "evening", "occasion", "party", "wedding", "prom"],
        "Vacation": ["vacation", "resort", "travel", "holiday", "beach", "cruise"],
    },
}

# "dress" here says how formal the garment is: dress pants, shirts and shoes are not dresses.
# The words are read as plain "pants", "shirts" and "shoes".
DRESS_AS_ADJECTIVE = r"\bdress[-_/\s]+(?=(?:pants?|shirts?|shoes?)(?:[-_/\s]|$))"

# "linen jersey", "jersey dress" and "jersey shorts" name a knit fabric, not a sports shirt.
# The word "jersey" is dropped there.
FABRIC_JERSEY = (
    r"(?<=\blinen[-_/\s])jerseys?(?=[-_/\s]|$)"
    r"|\bjersey[-_/\s]+(?=(?:dress(?:es)?|skirts?|shorts?|pants?|joggers?)(?:[-_/\s]|$))"
)

# "swim suit" and "bathing suit" are swimwear written as two words, not suits.
SPLIT_SWIMSUIT = r"\b(?:swim|bathing)[-_/\s]+(?=suits?(?:[-_/\s]|$))"

# A child's word in a phrase that does not name a child: a "baby tee" and "boy shorts" are
# adult clothes, "baby blue" is a colour, "girls night out" is an evening. Only that word is
# dropped, so "tee" and "shorts" still count. The separators exclude "/", so a
# /baby/ folder followed by a /tees/ folder is still a baby page.
NOT_A_CHILD = (
    r"\bbaby[-_\s]+(?=(?:tees?|t[-_\s]?shirts?|dolls?|blue|pink|yellow)(?![a-z]))"
    r"|\bboy[-_\s]+(?=(?:shorts?|briefs?)(?![a-z]))"
    r"|(?<=\bborrowed[-_\s]from[-_\s]the[-_\s])boys\b"
    r"|\bgirls['’]?[-_\s]+(?=(?:night|getaway)(?![a-z]))"
    r"|(?<=\bteenage[-_\s])girls\b"
    r"|\bjunior[-_\s]+(?=high(?![a-z]))"
)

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
