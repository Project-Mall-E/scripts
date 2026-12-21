# Mall-E Scripts

This repo contains the `get_store_url_and_tags` pipeline.

When running with `--store-in-database`, the default storage backend is **Supabase**. To use Firestore instead, set `STORAGE_BACKEND=firestore`.

See `get_store_url_and_tags/README.md` for full storage setup details.

Database DDL for the Supabase catalog (tables, RLS, `upsert_product_from_json`, migrations) lives under [`supabase/`](supabase/README.md).

## Running the stores (short-term setup)

To run the stores, start two scrapes at the same time, not one full run. This is a stop-gap until Abercrombie's category list is trimmed.

```bash
# Abercrombie alone, first 150 category URLs
mall-e-scrape --stores Abercrombie --max-urls-per-shop 150 \
  --store-in-database --summary-json <path>/summary_abercrombie.json --delete-stale-items 14

# Every other store, no cap
mall-e-scrape --stores "Hollister,AloYoga,BrandyMelville,Carhartt,PrincessPolly,Loft,Coach,Aritzia,Altar'dState,Anthropologie,Reformation" \
  --store-in-database --summary-json <path>/summary_others.json --delete-stale-items 14
```

- Why two runs: Abercrombie has about 800 category URLs, many of them overlapping subtypes and promo pages, and its config waits 20 to 40 s between pages. A full pass took over 3 hours to reach about 20% of them. `--max-urls-per-shop` applies to every store in a run, so Abercrombie gets its own run.
- Start both runs from the same folder: they share `debug/crawl_state.json` (daily page budget, rest after a block) and `debug/discovery_cache.json`.
- No products are saved until a run ends, so do not stop a run early: you lose the products it read. Page counts and blocks are written as they happen.
- Stores stop on their own after 3 blocks, when the 500-page daily page budget is used, or when no parser fits. Do not add proxies or other ways around a block.
- Run the tagger afterwards: `python -m get_store_url_and_tags enrich --stores <store list>`. `--limit N` counts rows by id before already-tagged ones are skipped, and `enrich` reads at most 1000 rows, so leave `--limit` off and name the stores that need tags.
- Delete this section when the Abercrombie category list is trimmed and one command covers all stores.

## Search quality eval

`get_store_url_and_tags/eval/` measures the `search_products` RPC with a fixed set of 30 queries (`search_queries.json`). Each query lists the product links (`expected_links`) a good result must include. The script prints recall@20 (the share of expected links in the first 20 results) per query and in total. It is read-only: it signs in as a test user and only calls the RPC.

```
export SUPABASE_URL=... SUPABASE_ANON_KEY=... SEARCH_EVAL_EMAIL=... SEARCH_EVAL_PASSWORD=...
python -m get_store_url_and_tags.eval.search_eval                   # score
python -m get_store_url_and_tags.eval.search_eval --suggest "hoodie" # top results, to pick expected links
```

A query with an empty `expected_links` is skipped and listed as unlabelled.

Baseline score: **not yet recorded.** The expected links must be picked by hand from the live catalogue, and the run that wrote this had no database access. Fill in `expected_links`, run the script, and write the score and date here.

## Development checks

```
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
uv run pre-commit install   # run ruff on every commit
```

## Logging

Only `main.py` configures logging. Logs go to stderr, so `--json` output on stdout stays valid JSON. Use `-v` for DEBUG. The log file goes to `./logs` by default; change it with `--log-dir DIR` or the `MALL_E_LOG_DIR` environment variable.
