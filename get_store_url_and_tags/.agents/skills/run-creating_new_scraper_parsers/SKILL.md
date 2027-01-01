---
name: run-creating_new_scraper_parsers 
description: Instructions for using the HTML dump feature to create new content parsers in the scrapers/ per-store structure. Includes the setup steps.
---

# Creating New Scraper Parsers

This skill helps you create new website product parsers using the HTML dump feature. The system navigates to a clothing category URL, captures the raw HTML, and parses items into `Product` objects.

## Prerequisites

Follow [Setup](../../../README.md#setup) in the package README. Run the commands below from the repo root.

### Scraper layout (examples)
- `scraping/scrapers/american_eagle.py` → American Eagle
- `scraping/scrapers/abercrombie.py` → Abercrombie
- New store → add `scraping/scrapers/<store_slug>.py` (a `CardScraper` subclass) and import it in `scraping/scrapers/__init__.py`

The main entry point supports dumping raw HTML with `--dump-item-html` so you can inspect the DOM offline while building a parser.

---

## Step 1: Dump the target HTML

Run the pipeline for the target store with HTML dump and a single URL per shop to speed things up:

```bash
uv run mall-e-scrape --stores <StoreName> --max-urls-per-shop 1 --dump-item-html
```

This writes `<url>-dump.html` files in `get_store_url_and_tags/debug/`.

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

## Step 3: Implement and register the scraper

Follow [How to add a new parser](../../../README.md#how-to-add-a-new-parser) in the package README. It has the example, the hooks and the import that registers the scraper. A new parser also needs a saved page and a test row: see [check-store and parser fixtures](../../../README.md#check-store-and-parser-fixtures).

---

## Size range pages

Add the store's plus, petite, tall, big and tall, and maternity clothing pages with the first version of its page list. Check the site's menu as well as its sitemap. See [Reusing the category URL list](../../../README.md#reusing-the-category-url-list---refresh-discovery) in the package README, under "Size range pages".

---

## Step 4: Verify

Run the pipeline for the new store and check that parsed fields look correct:

```bash
uv run mall-e-scrape --stores <StoreName> --max-urls-per-shop 1
```

Confirm in the output that item name, price, link, and at least one image URL are filled when the page provides imagery (or that `item_image_links` is empty only when the DOM has no usable images).

To see which stores have scrapers registered:

```bash
uv run python -c "from get_store_url_and_tags.scraping.scrapers import get_registered_store_names; print(get_registered_store_names())"
```
