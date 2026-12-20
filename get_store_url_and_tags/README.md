# Store Category URL Discovery and Tagging

Discovers category URLs from clothing store websites and scrapes product listings. Tags are auto-generated from navigation/breadcrumbs for use downstream.

## Setup (clean install)

You need **Python 3.8+**, a **virtualenv**, the packages in `requirements.txt`, and **Chromium** via Playwright. Create the environment as **`get_store_url_and_tags/.venv`** (matches the path used in examples below). Steps differ slightly by OS; pick your platform below.

### 1. Create a virtualenv and install Python dependencies

**macOS Linux (Ubuntu / Debian)**

```bash
cd /path/to/mall-e/scripts/get_store_url_and_tags
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

(If your Mac only has `python`, use `python` instead of `python3`; ensure it’s 3.8+ with `python3 --version` or `python --version`.)

### 2. Install Chromium for Playwright

With the virtualenv activated, install Playwright’s Chromium (required once per environment):

**Linux (Ubuntu)**  
Chromium needs system libraries (fonts, GPU, etc.). Install browser and deps in one step (may prompt for `sudo`):

```bash
playwright install --with-deps chromium
```

If you already ran `playwright install chromium` and then see missing-library errors when launching, run:

```bash
sudo playwright install-deps chromium
```

**macOS**  
No system deps needed. Just:

```bash
playwright install chromium
```

### 3. Run the script

Use the **repo root** so `scripts` is on `PYTHONPATH`:

**Linux / macOS**

```bash
cd /path/to/mall-e
source scripts/get_store_url_and_tags/.venv/bin/activate
PYTHONPATH=scripts python -m get_store_url_and_tags --stores Abercrombie
```

Alternatively, run from inside the script directory (Linux/macOS: `PYTHONPATH=. python -m get_store_url_and_tags ...`; 

**VS Code / Cursor:** The repo includes `.vscode/launch.json` with run configurations: default (parallel), **sequential** (`--sequential`), and single-store. Use the Run and Debug panel to start with or without the sequential flag.

---

## 1. How to Use

### Run from repo root (recommended)

From the repo root with virtualenv activated. **Linux/macOS:** set `PYTHONPATH=scripts` in the same line as the command. 

```bash
# Process all stores in config (discovery + scraping)
PYTHONPATH=scripts python -m get_store_url_and_tags

# Process only specific stores (comma-separated)
PYTHONPATH=scripts python -m get_store_url_and_tags --stores Abercrombie
PYTHONPATH=scripts python -m get_store_url_and_tags --stores "AmericanEagle,Abercrombie"

# Discovery only (no product scraping)
PYTHONPATH=scripts python -m get_store_url_and_tags --disable-fetch-clothing-items

# Output products as JSON
PYTHONPATH=scripts python -m get_store_url_and_tags --json

# Run browser with window visible (useful when sites use bot checks)
PYTHONPATH=scripts python -m get_store_url_and_tags --headless=false

# Use a custom config file
PYTHONPATH=scripts python -m get_store_url_and_tags --config ./my-stores.json
```

### Verify stores with debug options

```bash
# Dump discovered category URLs to debug/ (see section 5)
PYTHONPATH=scripts python -m get_store_url_and_tags --dump-store-urls --disable-fetch-clothing-items

# Limit how many category URLs are scraped per store (quick smoke test)
PYTHONPATH=scripts python -m get_store_url_and_tags --max-urls-per-shop 2

# Dump product page HTML to debug/ for building new parsers
PYTHONPATH=scripts python -m get_store_url_and_tags --dump-item-html --max-urls-per-shop 1 --stores AmericanEagle
```

---

## 2. Config Options

### CLI options (main.py)

| Option | Default | Description |
|--------|---------|-------------|
| `--stores` | (all) | Comma-separated store names to process |
| `--config` | `config/stores.json` | Path to JSON config file |
| `--dump-store-urls` | false | Write discovered URLs to `debug/<store>_urls_<timestamp>.json` |
| `--headless` | `true` | Run browser headless (`true` / `false`) |
| `--disable-fetch-clothing-items` | false | Only run discovery; do not scrape products |
| `--sequential` | false | Run discovery and scraping one store at a time (no parallel stores) |
| `--category` | (none) | After discovery, keep URLs whose normalized tags contain this path as **consecutive** segments (e.g. `Bottoms` matches `Womens/Bottoms` and `Womens/Bottoms/Jeans`|
| `--json` | false | Emit products as JSON to stdout |
| `--summary-json PATH` | - | Write the per-store run summary as JSON to PATH. The table always prints to stderr at the end of a run |
| `--dump-item-html` | false | Save product listing page HTML to `debug/<safe_url>-dump.html` for parser development |
| `--max-urls-per-shop` | (none) | Cap number of category URLs scraped per store (for debugging) |
| `--verbose` / `-v` | false | DEBUG logging |
| `--store-in-database` | false | Persist scraped products to the configured storage backend (see below) |
| `--delete-stale-items DAYS` | (none) | After the run, delete catalog rows not updated within the last `DAYS` days (see **Stale product cleanup** below) |

Each `--category` segment is normalized the same way as discovery tags (synonyms / casing). Tags on each URL are stored in **hierarchy order** (see `tagging/normalizer.py`), so multi-segment filters must appear in that same order as consecutive segments—single-segment filters (`New Arrivals`, `Bottoms`) are the most forgiving.

**Storage backends (when using `--store-in-database`):** The backend is chosen by the `STORAGE_BACKEND` environment variable. Default is **Supabase**.

To use **Firestore** instead, set:
- `STORAGE_BACKEND=firestore` (requires `secrets/firebase-serviceaccount.json`)

For **Supabase** (default), set:
- `SUPABASE_URL` — e.g. `https://<project>.supabase.co`
- `SUPABASE_SERVICE_ROLE_KEY` — your project’s service role key

Optional default for stale cleanup (used when `--delete-stale-items` is **not** passed on the CLI; CLI wins if both are set):

- `DELETE_STALE_ITEMS_DAYS` — positive integer; same meaning as `--delete-stale-items`

You can put these in a **`.env` file** in the current working directory (or package root); the app loads `.env` automatically via `python-dotenv` when you run `python -m get_store_url_and_tags`.

### Stale product cleanup (`--delete-stale-items`)

After discovery/scrape (and after upserts when `--store-in-database` is enabled), you can delete **Supabase** rows in `public.products` whose `updated_at` is older than **DAYS** days (UTC cutoff = now − DAYS days). `updated_at` is maintained by the DB when a row is upserted via `upsert_product_from_json`. Related `product_tags` rows are removed by `ON DELETE CASCADE`; unused `tags` rows may remain.

- **Requires `--store-in-database`.** Without it the run exits with an error before any network work.
- **Only stores refreshed in this run are cleaned.** A store that produced 0 products (for example its site changed or blocked the bot) keeps all its rows; the log names each skipped store. If no store produced products, nothing is deleted.
- **Not with `--disable-fetch-clothing-items`.** No store is refreshed then, so cleanup is skipped.
- **Scope:** If you pass `--stores A,B`, only stores in that list are considered. The delete call always receives an explicit list of store names, never "all stores".
- **Backend:** Implemented for **Supabase** only today. With `STORAGE_BACKEND=firestore`, the run logs an error and skips the delete (`NotImplementedError`).
- **Credentials:** Uses the same env vars as upsert (`SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`); the service role is required to delete past RLS.

Example:

```bash
PYTHONPATH=scripts python -m get_store_url_and_tags --stores Abercrombie --store-in-database --delete-stale-items 14
```

**Database setup:** Apply schemas from this repo’s [`../supabase/`](../supabase/README.md) in order: [`users.sql`](../supabase/schemas/users.sql) → [`stores.sql`](../supabase/schemas/stores.sql) → [`products.sql`](../supabase/schemas/products.sql), or run migrations from [`../supabase/migrations/`](../supabase/migrations/). That defines:

- Tables `products` (with `item_link` unique, `item_image_links`, `item_descriptions`, generated `search_vector`), `tags`, and `product_tags`
- Tables **`stores`** (unique store `name`) and **`store_favorites`** (`user_id` + `store_name`) for listing supported retailers and per-user favorites
- View `products_with_tags` (`security_invoker`) for reads
- RPC **`upsert_product_from_json(p jsonb)`** (idempotent on `item_link`; syncs tags; ensures a row in **`stores`** when `store` in the JSON is non-empty; accepts the same JSON shape as `Product` / `item_to_dict()`)

**Auth / RLS:** The scraper should use **`SUPABASE_SERVICE_ROLE_KEY`** only on trusted runners. That key **bypasses RLS** and is required to execute **`upsert_product_from_json`**. Signed-in app clients should use the **`authenticated`** (or **`anon`**) key: RLS grants **`authenticated`** read access (`SELECT`) to the catalog, **`stores`**, and each user’s own **`store_favorites`** rows (`insert`/`delete` favorites as that user). **`anon`** has no catalog or store list access unless you add policies. Do not ship the service role key in end-user apps. See [`../supabase/README.md`](../supabase/README.md) for example queries (URL, full text, tags, description tokens, favorites).

### Config file: `config/stores.json`

**Per-store fields:**

| Field | Required | Description |
|-------|----------|-------------|
| `name` | yes | Display name; must match scraper `STORE_NAME` if you have a scraper |
| `homepage` | yes | Start URL for discovery |
| `domain` | yes | Domain for robots.txt and filtering (e.g. `ae.com`) |
| `discovery_strategy` | no | `"auto"` (default), `"sitemap"`, `"navigation"`, or `"links"` — see below |
| `extra_category_patterns` | no | Regex list; URLs matching are kept as category pages |
| `extra_exclude_patterns` | no | Regex list; URLs matching are excluded |
| `max_path_depth` | no | Max path segments (e.g. 3 = `/a/b/c`); deeper URLs dropped |

**Discovery strategies:**

- **auto**: Try sitemap → navigation → link crawler; stop when a strategy returns URLs.
- **sitemap**: Only sitemap discovery.
- **navigation**: Only nav-menu discovery.
- **links**: Only link-crawler discovery.

**Global `settings` (optional in JSON):**

| Key | Default | Description |
|-----|---------|-------------|
| `rate_limit_seconds` | 1.2 | Per-domain delay between requests (polite crawler) |
| `rate_limit_jitter` | 0.0 | Optional ± seconds added to rate limit (e.g. 0.2); helps avoid bot detection |
| `max_retries` | 3 | Retries for HTTP/robots |
| `request_timeout_seconds` | 30.0 | Timeout for HTTP and browser |
| `max_crawl_depth` | 2 | Max depth for link crawler |
| `scrape_page_wait_seconds` | 2.5 | Wait after product listing page load before scraping |
| `scrape_scroll_delay_seconds` | 0.6 | Delay between scroll steps (human-like behavior) |
| `scrape_scroll_count` | 2 | Number of scroll steps per listing page |
| `navigation_wait_seconds` | 1.5 | Wait after goto before extracting nav links |
| `navigation_hover_delay_seconds` | 0.2 | Delay per nav hover |
| `navigation_post_hover_seconds` | 0.5 | Delay after hover block before extracting links |
| `link_crawler_post_goto_seconds` | 0.5 | Wait after each page.goto in link crawler |

Lower delays speed up runs but may increase bot-block risk on strict sites; all values are tunable per environment.

**Concurrency:** By default, discovery runs **in parallel** across stores (each store’s link retrieval is concurrent), and scraping runs **one task per store** in parallel (each store uses one browser context and sequential requests within that store to respect per-domain politeness; up to 5 store tasks at once). Use **`--sequential`** to run discovery and scraping one store at a time instead (useful for debugging, low-memory environments, or sites that are sensitive to concurrent traffic).

---

### Exit codes and run summary
Logs and the summary go to stderr; stdout holds only the product output. Exit code: `0` when every store with a parser returned products, `2` when one has no URLs, no products or crashed, `1` when the whole run fails. Statuses: `ok`, `no-parser`, `no-urls`, `no-products`, `error`, `disabled` (store turned off in config; never a failure).

## 3. Scrapers (product parsers)

Product listing pages are parsed by **per-store scrapers** in `scraping/scrapers/`. Each store that supports product scraping has a module that subclasses `BaseScraper` and implements `parse_html(soup, tags)`.

### How to add a new parser

1. **Dump sample HTML** for the store’s category page:
   ```bash
   PYTHONPATH=scripts python -m get_store_url_and_tags --dump-item-html --max-urls-per-shop 1 --stores YourStore
   ```
   Inspect `debug/<safe_url>-dump.html` to find selectors for product cards, name, price, link, image.

2. **Create** `scraping/scrapers/<store_slug>.py` (e.g. `loft.py`):
   - Define `STORE_NAME = "Loft"` (must match the `name` in `config/stores.json`).
   - Subclass `BaseScraper`, call `super().__init__(STORE_NAME)` and set `self.base_url`.
   - Implement `parse_html(self, soup: BeautifulSoup, tags: list[str]) -> List[Product]`:
     - Find product cards (e.g. by class or `data-*`).
     - For each card, extract name, price, link, image URLs, and optional facet text; tokenize into **unique lowercase words** in `item_descriptions` (`list[str]`, possibly empty).
     - Return `List[Product]` with `store`, `item_name`, `item_image_links` (`list[str]`, possibly empty), `item_link`, `price`, `tags`, `item_descriptions` (`list[str]` of unique words, possibly empty; defaults to `[]`).

3. **Register** the scraper in `scraping/scrapers/__init__.py`:
   - `from . import <store_slug>`
   - Add `<store_slug>.STORE_NAME: <store_slug>.<ClassName>` to `_REGISTRY`.

Stores in config but not in `_REGISTRY` will be discovered (URLs + tags) but their category pages will be skipped during scraping with a warning.

---

## 4. Adding More Stores to the List

1. **Add a store entry** in `config/stores.json` under `"stores"`:
   ```json
   {
     "name": "NewStore",
     "homepage": "https://www.newstore.com/",
     "domain": "newstore.com",
     "discovery_strategy": "auto"
   }
   ```
   Use `extra_category_patterns` / `extra_exclude_patterns` / `max_path_depth` if needed.

2. **Run discovery** (and optionally dump URLs to verify):
   ```bash
   PYTHONPATH=scripts python -m get_store_url_and_tags --stores NewStore --dump-store-urls --disable-fetch-clothing-items
   ```
   Check `debug/newstore_urls_<timestamp>.json` for discovered category URLs and tags.

3. **Optional: add a product scraper** so the pipeline can scrape products from that store (see section 3). If you don’t add a scraper, discovery still runs; scraping will log “No scraper available” for that store.

---

## 5. Verifying Stores (debug options)

- **Discovery only + dump URLs**  
  Confirms that category URLs and tags are found:
  ```bash
  PYTHONPATH=scripts python -m get_store_url_and_tags --dump-store-urls --disable-fetch-clothing-items
  ```
  Output: `debug/<store>_urls_<timestamp>.json` per store.

- **Limit category URLs per store**  
  Quick check that scraping runs without processing every category:
  ```bash
  PYTHONPATH=scripts python -m get_store_url_and_tags --max-urls-per-shop 2
  ```
  Only the first 2 discovered URLs per store are scraped.

- **Single store, verbose**  
  Debug one store with detailed logs:
  ```bash
  PYTHONPATH=scripts python -m get_store_url_and_tags --stores Abercrombie -v
  ```

- **Sequential (one store at a time)**  
  Run discovery and scraping without parallel stores (e.g. for debugging or low memory):
  ```bash
  PYTHONPATH=scripts python -m get_store_url_and_tags --sequential
  ```

- **Dump product page HTML**  
  Use when writing or fixing a parser:
  ```bash
  PYTHONPATH=scripts python -m get_store_url_and_tags --dump-item-html --max-urls-per-shop 1 --stores YourStore
  ```
  Saves HTML to `debug/<safe_url>-dump.html` for inspection.

Combine as needed, e.g. `--dump-store-urls --disable-fetch-clothing-items --max-urls-per-shop 1 --stores NewStore -v`.

---

## 6. Unit tests

The project includes a full unit test suite under `tests/`, using pytest with fakes and mocks. No real browsers or external services are required.

### Install test dependencies

With the same virtualenv you use for the script (or a dedicated one), install the test packages:

```bash
cd /path/to/mall-e/scripts/get_store_url_and_tags
source .venv/bin/activate
pip install -r requirements-test.txt
```

### Run tests

From the **repo root** (so `get_store_url_and_tags` is importable via `PYTHONPATH=scripts`):

**Linux / macOS**

```bash
cd /path/to/mall-e
source scripts/get_store_url_and_tags/.venv/bin/activate
PYTHONPATH=scripts python -m pytest scripts/get_store_url_and_tags/tests/ -v
```

**With coverage** (report and enforce ≥75% on the package):

```bash
PYTHONPATH=scripts python -m pytest scripts/get_store_url_and_tags/tests/ -v \
  --cov=get_store_url_and_tags --cov-report=term-missing --cov-fail-under=75
```

**From inside the script directory** (parent of the package must be on `PYTHONPATH`):

```bash
cd /path/to/mall-e/scripts
source get_store_url_and_tags/.venv/bin/activate
PYTHONPATH=. python -m pytest get_store_url_and_tags/tests/ -v --cov=get_store_url_and_tags --cov-report=term-missing
```


Tests are configured in `pytest.ini` (e.g. `asyncio_mode = auto`, `testpaths = tests`). Run a single file or test with:

```bash
PYTHONPATH=scripts python -m pytest scripts/get_store_url_and_tags/tests/test_config.py -v
PYTHONPATH=scripts python -m pytest scripts/get_store_url_and_tags/tests/test_config.py::test_load_config_explicit_path -v
```
