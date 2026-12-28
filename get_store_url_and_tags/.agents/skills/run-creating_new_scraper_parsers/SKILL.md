---
name: run-creating_new_scraper_parsers 
description: Instructions for using the HTML dump feature to create new content parsers in the scrapers/ per-store structure. Includes virtualenv setup.
---

# Creating New Scraper Parsers

This skill helps you create new website product parsers using the HTML dump feature. The system navigates to a clothing category URL, captures the raw HTML, and parses items into `Product` objects.

## Prerequisites

### Virtualenv
Commands below assume the project virtualenv is activated. From the package root (`scripts/get_store_url_and_tags`):

```bash
cd scripts/get_store_url_and_tags
source .venv/bin/activate   # or: . venv/bin/activate
```

After activation, use `python main.py` (or `python -m get_store_url_and_tags` when run with `PYTHONPATH` set from repo root).

### Scraper layout (examples)
- `scraping/scrapers/american_eagle.py` → American Eagle
- `scraping/scrapers/abercrombie.py` → Abercrombie
- New store → add `scraping/scrapers/<store_slug>.py` (a `CardScraper` subclass) and import it in `scraping/scrapers/__init__.py`

The main entry point supports dumping raw HTML with `--dump-item-html` so you can inspect the DOM offline while building a parser.

---

## Step 1: Dump the target HTML

Run the pipeline for the target store with HTML dump and a single URL per shop to speed things up:

```bash
# from scripts/get_store_url_and_tags with venv activated
python main.py --stores <StoreName> --max-urls-per-shop 1 --dump-item-html
```

This creates a `debug/` directory with files named `<url>-dump.html`.

---

## Step 2: Analyze the HTML

Inspect the dumped HTML (e.g. with your editor or grep). Find the container that wraps each product (often a `div` or `li` with a class like `product-card`, `product-tile`, etc.).

Note the selectors for:

- Product name  
- Price (sale vs list)  
- Product URL  
- Image URL(s)—listing cards may expose **multiple** `<img>` tags per product. Collect all usable absolute (or normalizable) URLs in **DOM order**, **dedupe** while preserving order, and pass them as `item_image_links: list[str]` (use `[]` when none).
- **Facet words** (color, fit, fabric, style hints on the card)—collect text from the card, then `collect_item_descriptions_from_card` yields **unique lowercase words** (first-seen order; use `[]` when none). Prefer stable `data-qa` / `data-testid` / `data-cmp` hooks; extend `scraping/card_descriptions.py` if the store needs new attribute patterns.

---

## Step 3: Implement the scraper

1. Create `scraping/scrapers/<store_slug>.py` with a `CardScraper` subclass (`scraping/card_scraper.py`).
2. Set `STORE_NAME` (must match the store name in config, e.g. `"Loft"`), `BASE_URL` and the selectors from Step 2. Selector lists are tried in order; the first match wins.
3. Override a hook only when selectors are not enough.

Example `scraping/scrapers/loft.py`:

```python
"""Loft product listing scraper."""

from ..card_scraper import CardScraper

STORE_NAME = "Loft"


class LoftScraper(CardScraper):
    STORE_NAME = STORE_NAME  # must match "name" in config/stores.json; registers the scraper
    BASE_URL = "https://www.loft.com"

    card_selectors = ['div[data-testid="product-tile"]', "div.product-tile"]
    name_selectors = ['[data-testid="tile-name"]', "h3"]
    price_selectors = ['[data-testid="tile-price"]', 'span[class*="price" i]']
    link_selectors = ["a[href]"]
    image_attrs = ("src", "data-src")
    image_keep = staticmethod(lambda url: "swatch" not in url)  # optional store rule
    title_noise_words = frozenset({"loft"})  # optional
    ready_selector = 'div[data-testid="product-tile"]'  # optional: JS-rendered grid

    # Optional: one hook per field when selectors are not enough.
    def extract_name(self, card):
        name = super().extract_name(card)
        return name.replace("New!", "").strip() if name else None
```

Hooks: `find_cards(soup)`, `extract_name`, `extract_price`, `extract_link`, `extract_images`, `extract_descriptions(card, name)`. A card with no name is skipped; cards with no price or link are dropped by `BaseScraper.scrape` (the completeness rule). Stores that need fully custom parsing subclass `BaseScraper` and implement `parse_html` instead.

---

## Step 4: Register the scraper

Import the module in `scraping/scrapers/__init__.py`: `from . import loft`. The class registers itself through `__init_subclass__` using its `STORE_NAME`; there is no registry dict to edit. Registering the same name twice raises `ValueError`. Pass `register=False` in the class line (for example in tests) to skip registration.

`get_scraper_for_store(store_name)` will then return an instance for that store; no change needed elsewhere.

---

## Size range pages

Add the store's plus, petite, tall, big and tall, and maternity clothing pages with the first version of its page list. Check the site's menu as well as its sitemap. See "Size range pages" in `README.md`.

---

## Step 5: Verify

With venv activated, run the pipeline for the new store and check that parsed fields look correct:

```bash
python main.py --stores <StoreName> --max-urls-per-shop 1
```

Confirm in the output that item name, price, link, and at least one image URL are filled when the page provides imagery (or that `item_image_links` is empty only when the DOM has no usable images).

To see which stores have scrapers registered:

```python
from get_store_url_and_tags.scraping.scrapers import get_registered_store_names

print(get_registered_store_names())
```
