# Store Category URL Discovery and Tagging

Discovers category URLs from clothing store websites and scrapes product listings. Tags are auto-generated from navigation/breadcrumbs for use downstream.

## Setup

You need Python 3.11.5 to 3.14 and [uv](https://docs.astral.sh/uv/). Dependencies are pinned in `uv.lock` at the repo root.

```bash
cd /path/to/mall-e/scripts
uv sync                                # creates .venv and installs the pinned versions
uv run playwright install chromium     # on Linux use: uv run playwright install --with-deps chromium
uv run mall-e-scrape --stores AmericanEagle --max-urls-per-shop 1
```

`python -m get_store_url_and_tags` works too, and so does the `mall-e-scrape` command with the venv activated.

**After you upgrade Playwright, run `playwright install chromium` again.** Each Playwright version needs the browser build it was released with. Skipping this gives a "browser executable not found" error on the first run.

To change a dependency, edit `pyproject.toml`, run `uv lock`, and commit `uv.lock`.

**VS Code / Cursor:** The repo includes `.vscode/launch.json` with run configurations: default (parallel), **sequential** (`--sequential`), and single-store. Use the Run and Debug panel to start with or without the sequential flag.

---

## 1. How to Use

### Run from repo root (recommended)

After `uv sync`, run from the repo root with `uv run mall-e-scrape ...`, or activate `.venv` and drop the `uv run` prefix.

```bash
# Process all stores in config (discovery + scraping)
mall-e-scrape

# Process only specific stores (comma-separated)
mall-e-scrape --stores Abercrombie
mall-e-scrape --stores "AmericanEagle,Abercrombie"

# Discovery only (no product scraping)
mall-e-scrape --disable-fetch-clothing-items

# Output products as JSON
mall-e-scrape --json

# Run browser with window visible (useful when sites use bot checks)
mall-e-scrape --headless=false

# Use a custom config file
mall-e-scrape --config ./my-stores.json
```

### Product page facts (`--enrich-pdp`)

```bash
# After the listings, read each due product page and store its facts
mall-e-scrape --stores AmericanEagle --enrich-pdp --store-in-database
# Read a page again after 14 days instead of the default 30 (setting: pdp_refresh_days)
mall-e-scrape --enrich-pdp --pdp-refresh-days 14 --store-in-database
```

A product is due when it is new, was never read, or was read more than `pdp_refresh_days` days ago. The stage reads the schema.org `Product` JSON-LD (also inside `@graph`) and fills `description`, `brand`, `sku`, `color_name`, `material`, `list_price`, `sale_price`, `in_stock`, `pdp_fetched_at` and the `product_images` table. `sale_price` is what the shopper pays now; `list_price` is set only when the page shows a higher struck-through price. A page that fails (block, timeout, no JSON-LD) is skipped, leaves `pdp_fetched_at` empty, and is tried again on the next run. Every page load goes through the crawl guard (pacing, block stop, daily budget). Without `--store-in-database` nothing records the read time, so every product is due and only the guard's recent-page memory skips pages. Apply `supabase/migrations/20261219150000_product_page_facts.sql` before using `--store-in-database` with this flag.

Hollister (same platform as Abercrombie) needs `--headless=false`: a headless session gets the "Client Challenge" page, a headed one loads the grid. It pages by clicking "Go to next page" (90 products a page, `max_pages` 5), and each colour has its own card, told apart by the `seq` value in the link.

A store whose JSON-LD lists only one photo can give the stage its own gallery reader: override `gallery_images(soup)` on the store's scraper. Abercrombie does: it reads every photo in the page's image section (`model1`, `prod1`, `life1` ...), dedupes by image id, and saves each at `policy=product-large` with its view name. Its image host ignores the Scene7 `req=exists` check, so the page is the only source. Run it with `--headless=false`: headless gets the bot check on the first page, and even headed Abercrombie answers "Client Challenge" after a few pages in one session. The crawl guard then backs off and stops the store for the run; the other stores go on.

### Sizes and stock

Each product has `sizes`: a list of `{"label", "system", "value", "in_stock"}`. `in_stock` is `null` when the store does not say, and `system` and `value` are `null` for a label the normalizer (`tagging/sizes.py`) does not know. The log names each unknown label once per store, and the run summary column `With sizes` counts the products that have sizes. A label that joins two letter sizes, such as `XS/S`, gives two entries with the same label and stock, one for each value, so a reader that shows labels must show each label once. `1XL` reads as `XL` and `1XLT` as `XLT` (the number counts the X's, as in `2XL`). Shopify's `Default Title` is not saved as a size.

| Store | Where the sizes come from | Extra page loads |
|---|---|---|
| Alo Yoga, Brandy Melville, Dolce Vita, Edikted, Steve Madden | the public Shopify feed `/products.json` (`shopify_size_feed` on the scraper), read once per run | about one per 250 products |
| Altar'd State | the size swatches on the listing card | none |
| Gymshark | the listing page's own data (first 60 products of a category) | none |
| Other stores | the product page's JSON-LD, only with `--enrich-pdp` and only when the page gives sizes | one per product |

The feed pages count against the daily page budget. Princess Polly's `robots.txt` disallows the feed with `?limit`, so it has no listing sizes.

### Robots.txt Crawl-delay
If a store's robots.txt has a `Crawl-delay` for `robots_agent` (or for `*`), that many seconds is the minimum delay for the store. The crawl guard (product pages) and the link crawler use the larger of this and their own delay; a larger own delay wins. The log says once per store which delay is used. Navigation discovery loads one page per store, so it has no delay to raise. `Request-rate` is not read.

### Reusing the category URL list (`--refresh-discovery`)
After a discovery that finds URLs, the run saves each store's URL list to `debug/discovery_cache.json`, with the time and the text the tags come from (link text, page title, breadcrumb). A later run uses the saved list while it is younger than `discovery_cache_days` (7), so no discovery pages load for that store. The robots.txt filter, dedupe and tagging still run on the saved URLs. The run summary has a `Cached` column. `--refresh-discovery` ignores the saved lists and replaces them. `discovery_cache_days: 0` turns the reuse off. A store whose discovery finds 0 URLs keeps its old saved list (log WARNING) and is not served from it. A list is not reused when the store's `homepage` or `discovery_strategy` changed, and a list made only of `seed_urls` is not saved.

A store may set `category_allow_list`: a list of full category URLs. Only the discovered URLs on that list are read (a trailing slash does not matter). The robots.txt filter still applies, and each listed URL that discovery did not find is logged as a WARNING. The saved list keeps every discovered URL. Abercrombie uses this, for the main women's and men's categories. Edikted uses it for its clothing collections, which leaves out sale, promotion and drop collections. Express uses it for its clothing pages; the listed URL is the one read, so the `ICID` parameter that its menu adds is left off. Nike uses it for its main clothing and shoe pages for women, men, girls and boys, out of about 6,000 pages in its category sitemap.

**Size range pages.** A store's pages for plus, petite, tall, big and tall, and maternity clothes belong on its list; sale, gift and trend pages do not. The page address gives the range (`tagging/size_ranges.py`). A page that names a range and no clothing type, such as `/collections/petite`, takes each product's type from the last garment word in its name, and a page named only for its range gets the store's `default_gender` when its address gives no tag. A name that states no type gives none. `tests/test_size_range_pages.py` checks each added page against a saved copy of the store's robots.txt (`tests/data/robots/`).

A store with `"discovery_strategy": "seed"` runs no discovery and reads its `seed_urls`. Use it when the category pages load but the site refuses our plain HTTP requests. Altar'd State uses it too: it has refused plain sitemap requests. Garage uses this: it answers HTTP 403 to our robots.txt and sitemap requests, so its list was made by hand from the category sitemap (2026-12-25), and new categories must be added by hand. A 403 on robots.txt blocks a store, so Garage has `"robots_read_by_hand": true`. **The robots.txt filter cannot protect such a store.** Read the site's robots.txt yourself when you change the list; a test checks the Garage list against the rules read on that date.

### Resting a blocked store (`--ignore-block-rest`)
When the crawl guard stops a store because of a block, it saves the time and reason in `debug/crawl_state.json`. The next runs skip that store before they open a page, and the log and run summary say why ("resting after a block until ..."). The rest is `block_rest_hours` (24) after the first block and doubles for each further block in a row, up to `max_block_rest_days` (7). A run that loads pages for the store with no block clears the count. Two runs at the same time share this file: they count against one page budget, a block that one run records also stops the store in the other, and a run does not clear a block that the other run recorded after its first page of the store. To try the store anyway, add `--ignore-block-rest`.

### Gallery images from an image server (`--gallery`)

```bash
# After the listings (and product pages), save every gallery view of each product
mall-e-scrape --stores AmericanEagle --gallery --store-in-database
```

A store with a `gallery` block in `config/stores.json` (American Eagle, on Scene7) gets its product photos from the image server, without loading the product page. For each product the stage takes the SKU from the last part of the product URL and asks `<host>/is/image/<company>/<sku>_<view>?req=exists,json` for every view in the block's `views` list. Views that answer `"catalogRecord.exists":"1"` are saved to `product_images`, in the order of the list, at `wid=<width>` (default 1200), with the view name. Add a view by editing the list; no code change. Checks use the image-server pacing (`image_delay_min_seconds`, `image_delay_max_seconds`) and the block backoff of the crawl guard. A product checked within `refresh_days` (default 7) is skipped. If one view gets no usable answer, the product keeps its earlier photos and is tried again on the next run. The stage runs after `--enrich-pdp`, so its photos replace the single page image. Apply `supabase/migrations/20261220090000_gallery_images_without_page.sql` first: before it, `product_images` was only written after a product page read.

### LLM tags with a local model (`enrich`)

```bash
python -m get_store_url_and_tags enrich --stores Abercrombie --limit 50
```

Needs Ollama running on this machine (default `http://localhost:11434`, model `qwen3.5:9b`; pass
`--model` or `--ollama-url` to change). It tags each product that has no LLM tags, or whose name,
description or image URLs changed (content hash), and writes `product_enrichment` (apply
`supabase/migrations/20261220100000_product_enrichment.sql` first). The model sees the text and the
first photo and answers JSON; values outside the word lists in `enrichment/vocab.py` are dropped.
Store colour, material, gender, kids section and size range win over the model. Thinking is off (about 3 s a product); a
product whose output fails validation is tried once more with thinking on. The two calls together get
at most 60 s of model time (`--max-seconds` changes it; with `--workers` it includes the wait for
Ollama). A failed product's log line shows each attempt, its time and Ollama's `done_reason`,
`eval_count` and `prompt_eval_count`. A thinking retry often ends with an empty answer, most likely
because the thinking fills the model's context. `search_terms` are for
search only, never filters. Each row stores `enrichment_model`, `enrichment_version`, `enriched_at`.
Exit code 2 means some products failed.

`enrich` reads every product of the named stores (without `--stores`: every store in the `stores`
table) in pages. The stores take turns: one product that needs tags from each store, lowest id first
inside a store. When a store has no more, the others go on. The run ends with the tagged, skipped and
failed counts for each store (skipped counts only the products read). `--limit N` tries to
tag at most N products: products skipped as already tagged do not count, and a product that fails
does. With `--force` no product is skipped. Reading stops once N products are found.

**Gender, kids section and size range** (`gender`, `kids_section`, `size_range`) are asked first.
The model also sees the store name, the category pages, and the store's gender, kids section and
size ranges. When the store gives two or more values, the model may only pick one of them, and a
product sold to both women and men is `unisex` unless its name says one. A range in the name or a
page address is a store fact. A size range or kids section from the model is kept only when the
text says it, and so is `unisex`; the model is told never to judge a body in a photo. When the gender is still empty, one short second
question asks for the empty fields, inside the same `--max-seconds`. Products with no store gender
are tagged first. A new `ENRICHMENT_VERSION` alone does not make a tagged product due.

`python -m get_store_url_and_tags.eval.classifier_eval` measures precision and coverage of the
three labels on the hand-labelled products in `eval/classifier_set.json` (read only; needs Ollama).

**Dropped values.** The run ends with the number of model values that were not in the word lists,
in total and for each field, then the 20 most frequent ones with their field and count. With
`--verbose`, the line of each product also shows its dropped values (cut to 60 characters). `null`
and empty text do not count, nor does a subcategory written in `category` that is moved to
`subcategory`. Only the answer that is used counts; a failed product adds nothing.

**Timing.** With `--verbose`, each product logs a DEBUG line with the photo download time, the model
time (both calls when it retried) and whether the thinking retry ran. The run ends with a totals
line (also printed on stdout): products, failed, retries, average photo time, average model time and
products per minute. A failed product still counts in the products and time totals.

Test run of 50 products (2026-12-20, `qwen3.5:9b`, local Ollama, 50 real rows, tags not saved):

```
enrich totals: products 50, failed 3, retries 21, avg photo 0.13s, avg model 16.44s, 3.6 products/min
```

A product that passed the first call took about 3.2 s of model time. The 21 retries (42%) took 40 s or
more each, and the 3 failures took 65 to 95 s before giving up. Photo download is not the
bottleneck. The "about 3 s a product" above holds only for products that need no retry.

That run is older than the handling of answers in a code block: `qwen3.5:9b` with thinking off can
put its JSON between ``` marks, which then counted as a bad answer and started the retry. Ten
products that had failed this way were all tagged by the first call on 2026-12-21, at about 3 s each.

**Parallel workers.** `--workers N` (default 1) tags N products at the same time with a thread
pool; only the main thread saves, so each product is saved once and a failed product (model error
or failed save) only counts as failed. Ollama answers requests at the same time only when its server runs with `OLLAMA_NUM_PARALLEL` set
(for the systemd service: `sudo systemctl edit ollama`, add `[Service]` and
`Environment="OLLAMA_NUM_PARALLEL=4"`, then `sudo systemctl restart ollama`). **The default model
`qwen3.5:9b` does not support this:** with `OLLAMA_NUM_PARALLEL=4` set, Ollama 0.20.7 logs
`model architecture does not currently support parallel requests` (architecture `qwen35`) and loads
one slot. `--workers` helps only with a model whose architecture supports parallel requests; check
the Ollama log for `Parallel:N` after the first request. Each extra slot also adds KV-cache memory on
the GPU (this 12 GB card holds 8.9 GB with one slot).

Measured on the same 50 rows (2026-12-20, `qwen3.5:9b`, tags not saved, one slot):

| Workers | Products/min | Note |
|---|---|---|
| 1 | 3.6 | avg model time 16.5 s |
| 4 | 3.6 | requests queue inside Ollama, so there is no speed-up; avg model time 64.6 s is mostly waiting |

Speed with a model that does support parallel slots is not measured.

### Verify stores with debug options

```bash
# Dump discovered category URLs to debug/ (see section 5)
mall-e-scrape --dump-store-urls --disable-fetch-clothing-items

# Limit how many category URLs are scraped per store (quick smoke test)
mall-e-scrape --max-urls-per-shop 2

# Check one store end to end: discovery, one category page, a short report
python -m get_store_url_and_tags check-store AmericanEagle
# Same, and save the cleaned page as tests/fixtures/<store_slug>/<name>.html
python -m get_store_url_and_tags check-store AmericanEagle --save-fixture

# Dump product page HTML to debug/ for building new parsers
mall-e-scrape --dump-item-html --max-urls-per-shop 1 --stores AmericanEagle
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
| `--dump-item-html` | false | Save product listing page HTML to `debug/<host-path-words>-<hash>-dump.html` (same `debug/` folder as the URL dumps, name capped well under 255 bytes) |
| `--max-urls-per-shop` | (none) | Cap number of category URLs scraped per store (for debugging). Takes the first ones after the read-order sort, so each run takes the ones read longest ago |
| `--verbose` / `-v` | false | DEBUG logging |
| `--store-in-database` | false | Persist scraped products to the configured storage backend (see below) |
| `--delete-stale-items DAYS` | (none) | After the run, delete catalog rows not updated within the last `DAYS` days (see **Stale product cleanup** below) |

Each `--category` segment is normalized the same way as discovery tags (synonyms / casing). Tags on each URL are stored in **hierarchy order** (see `tagging/normalizer.py`), so multi-segment filters must appear in that same order as consecutive segments—single-segment filters (`New Arrivals`, `Bottoms`) are the most forgiving.

**Storage (when using `--store-in-database`):** Products are saved to **Supabase**. `STORAGE_BACKEND` can be unset or `supabase`; any other value stops the run with an error.

Set:
- `SUPABASE_URL` — e.g. `https://<project>.supabase.co`
- `SUPABASE_SERVICE_ROLE_KEY` — your project’s service role key
- `SUPABASE_UPSERT_BATCH_SIZE` — optional; products saved per call to `upsert_products_from_json` (default 200). A batch that hits the database statement timeout (code 57014) is sent once more after 5 seconds. A batch that still fails is split in halves until a part is saved or holds one product, so one bad product in 200 costs at most 18 calls. Each failed call is logged with its size, error code and duration. Needs migration `20261220140000_upsert_products_from_json.sql` on the database; without it every batch fails and is split down to single saves (slow but correct).

Optional default for stale cleanup (used when `--delete-stale-items` is **not** passed on the CLI; CLI wins if both are set):

- `DELETE_STALE_ITEMS_DAYS` — positive integer; same meaning as `--delete-stale-items`

You can put these in a **`.env` file** in the current working directory (or package root); the app loads `.env` automatically via `python-dotenv` when you run `python -m get_store_url_and_tags`.

### Stale product cleanup (`--delete-stale-items`)

After discovery/scrape (and after upserts when `--store-in-database` is enabled), you can delete **Supabase** rows in `public.products` whose `updated_at` is older than **DAYS** days (UTC cutoff = now − DAYS days). `updated_at` is maintained by the DB when a row is upserted via `upsert_product_from_json`. Related `product_tags` rows are removed by `ON DELETE CASCADE`; unused `tags` rows may remain.

- **Requires `--store-in-database`.** Without it the run exits with an error before any network work.
- **Only stores refreshed in this run are cleaned.** A store that produced 0 products (for example its site changed or blocked the bot) keeps all its rows; the log names each skipped store. If no store produced products, nothing is deleted.
- **Only stores that finished are cleaned.** A store is also skipped when the crawl guard stopped it part way (block or budget; the log names the store and the reason) or when it scraped fewer URLs than discovery found (for example with `--max-urls-per-shop`). The pages it did not reach would otherwise look stale. A store that scraped all its URLs is cleaned as before.
- **Not with `--disable-fetch-clothing-items`.** No store is refreshed then, so cleanup is skipped.
- **Scope:** If you pass `--stores A,B`, only stores in that list are considered. The delete call always receives an explicit list of store names, never "all stores".
- **Credentials:** Uses the same env vars as upsert (`SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`); the service role is required to delete past RLS.

Example:

```bash
mall-e-scrape --stores Abercrombie --store-in-database --delete-stale-items 14
```

**Database setup:** Apply schemas from this repo’s [`../supabase/`](../supabase/README.md) in order: [`users.sql`](../supabase/schemas/users.sql) → [`stores.sql`](../supabase/schemas/stores.sql) → [`products.sql`](../supabase/schemas/products.sql), or run migrations from [`../supabase/migrations/`](../supabase/migrations/). That defines:

- Tables `products` (with `item_link` unique, `item_image_links`, `item_descriptions`, generated `search_vector`), `tags`, and `product_tags`
- Tables **`stores`** (unique store `name`) and **`store_favorites`** (`user_id` + `store_name`) for listing supported retailers and per-user favorites
- View `products_with_tags` (`security_invoker`) for reads
- RPC **`upsert_product_from_json(p jsonb)`** (idempotent on `item_link`; syncs tags; ensures a row in **`stores`** when `store` in the JSON is non-empty; accepts the same JSON shape as `Product` / `item_to_dict()`)

**Auth / RLS:** The scraper should use **`SUPABASE_SERVICE_ROLE_KEY`** only on trusted runners. That key **bypasses RLS** and is required to execute **`upsert_product_from_json`**. Signed-in app clients should use the **`authenticated`** (or **`anon`**) key: RLS grants **`authenticated`** read access (`SELECT`) to the catalog, **`stores`**, and each user’s own **`store_favorites`** rows (`insert`/`delete` favorites as that user). **`anon`** has no catalog or store list access unless you add policies. Do not ship the service role key in end-user apps. See [`../supabase/README.md`](../supabase/README.md) for example queries (URL, full text, tags, description tokens, favorites).


### Hidden products (stores that stay blocked)

Cleanup skips a store that gave 0 products, so a store that stays blocked keeps its old rows. Every upsert sets `products.last_seen_at`. The catalog view `products_with_tags`, `search_catalog` and `search_catalog_facets` do not return a product whose `last_seen_at` is older than `catalog_stale_days()` (default 30; set it with `alter database postgres set app.catalog_stale_days = '45'`). The row stays in the table, and a later good run shows the product again. A run with `--store-in-database` logs the hidden count per store (`Hidden products for store ...`). `last_seen_at` is a separate column from `updated_at`, because `updated_at` also moves when enrichment or a trigger touches the row. The migration is `supabase/migrations/20261220130000_products_last_seen_at.sql`; its rollback is in `supabase/rollbacks/`.

### Config file: `config/stores.json`

**Per-store fields:**

| Field | Required | Description |
|-------|----------|-------------|
| `name` | yes | Display name; must match scraper `STORE_NAME` if you have a scraper |
| `homepage` | yes | Start URL for discovery |
| `domain` | yes | Domain for robots.txt and filtering (e.g. `ae.com`) |
| `discovery_strategy` | no | `"auto"` (default), `"sitemap"`, `"navigation"`, `"links"`, or `"seed"` (no discovery: read only the store's `seed_urls`) — see below |
| `extra_category_patterns` | no | Regex list; URLs matching are kept as category pages |
| `extra_exclude_patterns` | no | Regex list; URLs matching are excluded |
| `max_path_depth` | no | Max path segments (e.g. 3 = `/a/b/c`); deeper URLs dropped |
| `default_gender` | no | `"Womens"` or `"Mens"`: the gender of a product whose pages and name give none. Set it only for a store whose menu has one gender and no children's section (Bonobos, Brandy Melville, Edikted, Garage, Princess Polly, Skims). See **Gender and kids tags** below |
| `parser` | no | `"structured"` = read only the JSON-LD `Product`/`ItemList`/`@graph` data on the page (`scraping/structured.py`), ignoring any registered scraper. Without it, a store with no registered scraper still tries JSON-LD, but stops after `fallback_probe_pages` empty URLs in a row; with it, every URL is loaded. An `ItemList` with only URLs gives nothing (product pages are not fetched). |

**Gender and kids tags** (`tagging/gender.py`). A product gets `Womens`, `Mens`, `Kids` or `Unisex` from its category pages. When the pages give none, the name can give one (`men's`, `women's`, `unisex`), then the store's `default_gender`. A name that says the product is for children (`Kids' ...`, `Boys' ...`, `Toddler ...`, `(Child/Youth)`) gives `Kids` in place of an adult tag from the page. A children's product keeps `Kids` and also gets each section that its page addresses and name give: `Girls`, `Boys`, `Toddler`, `Baby`. A child's word in an adult phrase does not count (`baby tee`, `baby doll`, `baby blue`, `boy shorts`, `girls night out`, `borrowed from the boys`; the list is `NOT_A_CHILD` in `tagging/vocabulary.py`). A saved product changes only when its page is read and saved again.

**Discovery strategies:**

- **auto**: Try sitemap → navigation → link crawler; stop when a strategy returns URLs.
- **sitemap**: Only sitemap discovery.
- **navigation**: Only nav-menu discovery.
- **links**: Only link-crawler discovery.

**Per-store crawl fields (optional, in a store entry):** `crawl_delay_min_seconds`, `crawl_delay_max_seconds`, `block_backoff_seconds` and `daily_page_budget`. A field the store does not set comes from `settings`. The loader rejects a store whose min delay is larger than its max delay.

**Per-store headed browser (optional, owner approval needed per store):** `"headless": false` in a store's entry gives that store a headed (visible) browser even when the run is headless (the `--headless` default is `true`). Use it only for a store that serves a bot check to headless traffic, and only after the owner approves it for that store (terms of service); do not set it for a store whose robots.txt disallows our pages. The headed browser is separate from the headless one, so other stores in the same run stay headless. On Linux with no `DISPLAY`, the run starts a virtual display with Xvfb (`sudo apt install xvfb`); with a display it uses that one. If there is no display and Xvfb is missing, that store is skipped with a clear error in the log and its `stopped_reason`; the other stores go on. Abercrombie and Garage set it. Only the scraping phase uses it: discovery is unchanged.

**Saved cookies (optional, owner approval needed per store):** `"keep_session": true` makes a store reuse its cookies and local storage. Discovery and scraping for the store start from the saved state, and the state is saved again when each page closes (the last page to close wins). The file is `debug/sessions/<store>.json`, mode 600, in the folder git ignores. **The file holds cookies, which can identify a session: do not share it, commit it or paste it in a ticket.** The code never logs or prints it. `--fresh-session` starts without loading the saved state; this run's cookies then replace the old file. Delete the file to forget a store's session. Only cookies the store sets are kept; the code does not solve or bypass a challenge page. Using it for a store is a terms-of-service decision; do not set it for a store whose robots.txt disallows our pages.

**Per-store proxy (optional, owner approval needed per store):** `"proxy_env": "NAME"` names an environment variable that holds the proxy URL (`http://user:pass@host:port`; several URLs separated by commas form a pool, and one is picked per store for the whole run). The URL and login are never stored in the JSON file or logged; the log only says that the store uses a proxy. If the variable is unset the store fails instead of fetching directly. While a store uses a proxy, each category URL is checked against robots.txt before it is loaded; a disallowed URL is skipped. Only the scraping phase uses the proxy: discovery pages and pagination links inside one category are not checked or proxied. Do not set it for a store whose robots.txt disallows our pages.

**Global `settings` (optional in JSON):**

| Key | Default | Description |
|-----|---------|-------------|
| `rate_limit_seconds` | 1.2 | Per-domain delay between requests (polite crawler) |
| `rate_limit_jitter` | 0.0 | Optional ± seconds added to rate limit (e.g. 0.2); helps avoid bot detection |
| `crawl_delay_min_seconds` / `crawl_delay_max_seconds` | 2 / 5 | Product scraping: random wait between two page loads on one store; one page at a time per store |
| `daily_page_budget` | 500 | Page loads per store per day (a store can set its own `daily_page_budget`); navigation and link crawler page loads count too (own "Disc. pages" column in the summary); the store stops when used. Kept in `debug/crawl_state.json`, which runs at the same time share (file lock on `crawl_state.json.lock`) |

The link crawler loads at most `link_crawler_max_pages` pages per store (default 15; set it in a store entry). Navigation and link crawler loads use the same crawl guard as scraping: same pacing, same block backoff and stop.

**Order of category pages.** Within a store, a run reads the category pages it never read first, in the order discovery found them, then the others with the oldest read first. A store whose budget ends before its list does therefore starts the next run with the pages it did not reach. A page that was tried and gave 0 products (empty, or failed to load) counts as read for the order; a page that a block or the budget stopped before it gave products does not. The times are kept 60 days in `debug/crawl_state.json` and are written when the run ends, so a killed run does not change the order.
| `recent_page_days` | 7 | A product page fetched within this many days is not fetched again (`CrawlGuard.should_skip`) |
| `image_delay_min_seconds` / `image_delay_max_seconds` | 0.5 / 1.5 | Separate limit for image servers (`CrawlGuard.before_image`) |
| `block_backoff_seconds` | [30, 120] | On HTTP 403/429 or a bot-check page (its title, or a bot-check marker in a page under `suspect_block_bytes`): wait these times and retry, then stop that store for the run |
| `max_blocks_per_run` | 3 | Blocks on one store in one run, counted over all its URLs and stages (listing, product page, gallery). A good page load does not reset the count. At the limit the store stops for the run and the reason is logged once |
| `fallback_probe_pages` | 2 | A store with no registered parser (JSON-LD fallback) stops after this many URLs in a row with 0 products. 0 = never stop. Not used for `"parser": "structured"` stores |
| `block_delay_factor` / `max_block_delay_seconds` | 4 / 300 | After a block, the store's delay range is multiplied by the factor (up to the maximum) and stays raised for the rest of the run, even after good pages. Logged at WARNING; the run summary lists the final delay of each slowed store |
| `block_rest_hours` / `max_block_rest_days` | 24 / 7 | When a block stops a store, the time, the reason and a count of blocks in a row are saved in `debug/crawl_state.json`. The next runs skip that store (log line and run summary say why) until the rest is over: `block_rest_hours` after the first block, doubled for each further block in a row, up to `max_block_rest_days`. A run that loads pages for the store without a block clears the count. Run the store anyway with `--ignore-block-rest` (manual test) |
| `save_every_category_urls` | 10 | With `--store-in-database`: a store saves its new and changed products after this many category URLs, and again when it is done. A failed save is logged and tried again at the next one. Must be at least 1 |
| `max_retries` | 3 | Retries for the robots.txt fetch and the sitemap fetch |
| `request_timeout_seconds` | 30.0 | Timeout for HTTP and browser |
| `robots_agent` | `ClothingAggregatorBot` | Product token matched against robots.txt rules; also sent as the User-Agent on the robots.txt request |
| `user_agent` | empty (the browser's own) | Full User-Agent the browser sends on page requests. Empty: the browser's own user agent, with only the `HeadlessChrome` token changed to `Chrome`, so the version matches the client hints. A string you set is sent as is; the run logs a WARNING when it names another Chrome major than the browser |
| `browser_channel` | none | `"chrome"` runs the installed Google Chrome instead of Playwright's bundled Chromium |
| `http_identity` | `robots_agent` | Which of the two names plain HTTP requests (robots.txt, sitemaps) send as User-Agent: `robots_agent` or `user_agent` |
| `max_crawl_depth` | 2 | Max depth for link crawler |
| `scrape_page_wait_seconds` | 2.5 | Wait after product listing page load before scraping |
| `scrape_scroll_delay_seconds` | 0.6 | Delay between scroll steps (human-like behavior) |
| `scrape_scroll_count` | 2 | Number of scroll steps per listing page |
| `navigation_wait_seconds` | 1.5 | Wait after goto before extracting nav links |
| `navigation_hover_delay_seconds` | 0.2 | Delay per nav hover |
| `navigation_post_hover_seconds` | 0.5 | Delay after hover block before extracting links |
| `link_crawler_post_goto_seconds` | 0.5 | Wait after each page.goto in link crawler |

**Identity and robots.txt.** Both names live in `settings` (`robots_agent`, `user_agent`) and nowhere else. robots.txt rules are read for `robots_agent`, falling back to the `*` group. Page requests go through a real browser, which sends `user_agent` (by default its own, with only `HeadlessChrome` replaced by `Chrome`, and with `navigator.webdriver` hidden) because many stores block obvious bots. So the rules we obey are the bot's, while the pages are fetched like a browser. Plain HTTP requests send the name chosen by `http_identity` (default `robots_agent`); robots.txt rules are always matched for `robots_agent`. Every request type and its identity:

| Request | Identity sent |
|---|---|
| robots.txt | `http_identity` (default `robots_agent`) |
| sitemap.xml and sitemap index files | `http_identity` (default `robots_agent`) |
| Category, product and navigation pages (browser) | `user_agent` |
| Link crawler pages (browser) | `user_agent` |
| Image requests made by the browser | `user_agent` |

Use of this setup (and of `browser_channel`) for a store whose robots.txt disallows the pages we fetch for `robots_agent` is not allowed. Whether to use it for each store is a terms-of-service decision for the owner. When `http_identity` is `user_agent` and `user_agent` is empty, plain HTTP requests send `robots_agent`.

Whether to keep that split is a product and legal decision for the owner; change the two settings to align them. robots.txt follows RFC 9309: 200 parses the rules (`*` and a closing `$` are wildcards, and the longest matching rule wins, with `Allow` on a tie), 401 or 403 blocks the whole domain for the run (the site refused the request), any other 4xx such as 404 or 410 allows everything, and 5xx, timeout or connection error (after `max_retries` retries) blocks the whole domain for the run with a WARNING.

**A refused robots.txt.** On 401 or 403 the store loads no discovery or product page in that run. The log has a WARNING, and the run summary shows the status `blocked` with a line such as `Shop stopped early: robots.txt for www.shop.com answered HTTP 403` (exit code 2). Its stored products are kept. This is stricter than RFC 9309, which permits a crawler to go on after any 4xx. If you have read the store's robots.txt by hand (for example in your own browser) and it permits our pages, set `"robots_read_by_hand": true` on the store in `stores.json`. The store then runs as before: a 401 or 403 counts as "no rules". The setting covers the store's `domain` and `extra_domains`. It changes nothing when robots.txt answers 200 (the rules apply) or with a 5xx, timeout or connection error (still blocked). On 2026-12-26, Carhartt and Aritzia also answered 403. The owner turned the setting on for both.

Lower delays speed up runs but may increase bot-block risk on strict sites; all values are tunable per environment.

**Concurrency:** By default, discovery runs **in parallel** across stores (each store’s link retrieval is concurrent), and scraping runs **one task per store** in parallel (each store uses one browser context and sequential requests within that store to respect per-domain politeness; at most `max_concurrent_stores` store tasks at once). Use **`--sequential`** to run discovery and scraping one store at a time instead (useful for debugging, low-memory environments, or sites that are sensitive to concurrent traffic).

Two settings in the `settings` block of `config/stores.json` control how stores start in a parallel run:

| Setting | Default | Meaning |
|---|---|---|
| `store_start_jitter_seconds` | 120 | Each store waits a random 0 to this many seconds before discovery starts, and again before scraping starts. This spreads the first requests over time instead of sending them all at once. `0` turns the wait off. A run of one store does not wait. |
| `max_concurrent_stores` | 3 | How many stores run discovery, and how many run scraping, at the same time. A store that is waiting does not use a slot. Must be 1 or more. |

`--sequential` ignores both settings: one store runs at a time and nobody waits. A parallel run of one store does not wait either. A store whose URL list comes from the saved list (`discovery_cache_days`) starts at once, because it sends no requests. `check-store` tests one store, so it does not wait.

---

### Links that are saved
A product is saved only when its `item_link` uses https and its host is the store's `domain`, a subdomain of it or one of its `extra_domains`. A photo link is kept only when it uses https; photo hosts can differ from the store's host. A link with a user name, a space or a backslash before the path is refused. The run summary counts what was refused per store (`Refused products`, `Refused photos`; `refused_products`, `refused_photos` in the JSON), and the log names up to 3 of each. Rows saved by an earlier run are not changed.

The photo download of `enrich` opens https links to public addresses only, also after a redirect. It takes only `image/*` answers of at most 10 MB and uses no proxy (`HTTPS_PROXY` is ignored). Its last line counts the refused photos.

### Exit codes and run summary
Logs and the summary go to stderr; stdout holds only the product output. Exit code: `0` when every store with a parser returned products, `2` when one has no URLs, no products or crashed, `1` when the whole run fails. Statuses: `ok`, `no-parser`, `no-urls`, `no-products`, `error`, `blocked` (the crawl guard stopped the store for a block; exit code 2; pages, skipped and blocks still show, also for a store on the fallback parser), `disabled` (store turned off in config; never a failure).

The table and the JSON give, for each store, the products saved and the products that failed to save (`saved`, `save_failed`; `-` or `null` without `--store-in-database`). The JSON also gives `distinct_links` and `distinct_links_no_query` (the same links without the query part). The log warns when a store has more than 3 distinct links for each link without the query part. The `run` object in the JSON holds the git commit of the code (`null` when git cannot tell; uncommitted changes do not show), `started_at`, `ended_at` and the command line `options`. Values taken from the environment, such as `DELETE_STALE_ITEMS_DAYS`, are not in it.

## 3. Scrapers (product parsers)

Product listing pages are parsed by **per-store scrapers** in `scraping/scrapers/`. Each store that supports product scraping has a module with a `CardScraper` subclass (selectors only). Stores that need fully custom parsing subclass `BaseScraper` and implement `parse_html(soup, tags)`.

### How to add a new parser

1. **Dump sample HTML** for the store’s category page:
   ```bash
   mall-e-scrape --dump-item-html --max-urls-per-shop 1 --stores YourStore
   ```
   Inspect `debug/<safe_url>-dump.html` to find selectors for product cards, name, price, link, image.

2. **Create** `scraping/scrapers/<store_slug>.py` with a `CardScraper` subclass (`scraping/card_scraper.py`). Set `STORE_NAME` (it must match the `name` in `config/stores.json`), `BASE_URL` and the selectors. Selector lists are tried in order; the first match wins. Full example:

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

3. **Import the module** in `scraping/scrapers/__init__.py` (`from . import loft`). The class registers itself under its `STORE_NAME`; there is no registry to edit.

Stores in config without a scraper are still discovered (URLs + tags). During scraping they try the JSON-LD fallback on their category pages, and stop after `fallback_probe_pages` URLs in a row with 0 products (default 2). The log says why once, and the run summary shows it as the stop reason. A store with `"parser": "structured"` is not probed: it keeps loading every URL.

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
   mall-e-scrape --stores NewStore --dump-store-urls --disable-fetch-clothing-items
   ```
   Check `debug/newstore_urls_<timestamp>.json` for discovered category URLs and tags.

3. **Optional: add a product scraper** so the pipeline can scrape products from that store (see section 3). If you don’t add a scraper, discovery still runs; scraping tries the JSON-LD fallback on the first `fallback_probe_pages` URLs, then stops that store and logs “No scraper available” if it found nothing.

---

## 5. Verifying Stores (debug options)

- **Discovery only + dump URLs**  
  Confirms that category URLs and tags are found:
  ```bash
  mall-e-scrape --dump-store-urls --disable-fetch-clothing-items
  ```
  Output: `debug/<store>_urls_<timestamp>.json` per store.

- **Limit category URLs per store**  
  Quick check that scraping runs without processing every category:
  ```bash
  mall-e-scrape --max-urls-per-shop 2
  ```
  Only the first 2 discovered URLs per store are scraped.

- **Single store, verbose**  
  Debug one store with detailed logs:
  ```bash
  mall-e-scrape --stores Abercrombie -v
  ```

- **Sequential (one store at a time)**  
  Run discovery and scraping without parallel stores (e.g. for debugging or low memory):
  ```bash
  mall-e-scrape --sequential
  ```

- **Dump product page HTML**  
  Use when writing or fixing a parser:
  ```bash
  mall-e-scrape --dump-item-html --max-urls-per-shop 1 --stores YourStore
  ```
  Saves HTML to `debug/<safe_url>-dump.html` for inspection.

Combine as needed, e.g. `--dump-store-urls --disable-fetch-clothing-items --max-urls-per-shop 1 --stores NewStore -v`.

---

## 6. Unit tests

The project includes a full unit test suite under `tests/`, using pytest with fakes and mocks. No real browsers, external services or Docker are required. The tests only read the SQL text; to run the SQL after a database change, use `bash supabase/tests/check.sh` (see [`supabase/README.md`](../supabase/README.md)).

### Install test dependencies

`uv sync` installs the test packages too (the `dev` group). From the repo root:

```bash
uv run python -m pytest get_store_url_and_tags/tests/ -v
```

**With coverage** (report and enforce 75% on the package):

```bash
uv run python -m pytest get_store_url_and_tags/tests/ -v \
  --cov=get_store_url_and_tags --cov-report=term-missing --cov-fail-under=75
```

Tests are configured in the repo's `pyproject.toml` (`[tool.pytest.ini_options]`). Run a single file or test with:

```bash
uv run python -m pytest get_store_url_and_tags/tests/test_config.py -v
uv run python -m pytest get_store_url_and_tags/tests/test_config.py::test_load_config_explicit_path -v
```


## check-store and parser fixtures

`check-store <Name>` starts at once: it skips the random start wait (`store_start_jitter_seconds`)
and keeps every other delay. It prints a line to stderr when discovery starts and when the scrape
starts. It runs discovery for one store, scrapes the first category page and prints the
strategy, URL count, 5 sample URLs with tags, product count, the share of products missing each
field, and 3 sample products. Exit code 0 when the store gave products, 2 when it did not, 1 for
an unknown store. `--save-fixture` strips scripts (JSON data scripts stay), styles, comments and
inline handlers, and saves the page under `tests/fixtures/<store_slug>/`. No cookies or headers
are saved.

Every registered parser needs a fixture and a row in `EXPECTED` in
`tests/test_parser_fixtures.py` (file, product count, one known product). The test fails when a
new parser has none. Fixture tests run offline.
