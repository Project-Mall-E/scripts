# Mall-E Scripts

This repo contains the `get_store_url_and_tags` pipeline.

When running with `--store-in-database`, products are saved to **Supabase**.

See `get_store_url_and_tags/README.md` for full storage setup details.

Database DDL for the Supabase catalog (tables, RLS, `upsert_product_from_json`, migrations) lives under [`supabase/`](supabase/README.md).

## Running the stores

One command runs every enabled store (a store with `disabled_reason` is skipped):

```bash
mall-e-scrape --store-in-database --summary-json <path>/summary.json --delete-stale-items 14
```

- Disabled, because a bot check blocks them: Loft, Coach, Aritzia, Reformation, Anthropologie and Altar'd State. `disabled_reason` in `config/stores.json` gives the block and the date. To enable a store again, remove it.
- Abercrombie reads only the categories in its `category_allow_list` in `config/stores.json`.
- Each store saves its products after every 10 category URLs (`save_every_category_urls`), before the product page stages and when it is done. A run that stops loses at most the products since the last save; product page data read since the listings were saved is lost too. The stale delete runs only at the end. Page counts and blocks are written as they happen.
- Stores stop on their own after 3 blocks, when the 500-page daily page budget is used, or when no parser fits. Do not add proxies or other ways around a block.
- American Eagle puts the menu path in a product address, so one product has several addresses. A run treats addresses that end in the same product and color number as one product, and a save keeps the address the database already has (`utils/product_key.py`). Favorites and lists hold that address.
- Run the tagger afterwards: `python -m get_store_url_and_tags enrich --stores <store list>`. Add `--limit N` to try at most N products; already-tagged products are skipped and do not count.

## Search quality eval

`get_store_url_and_tags/eval/` measures the `search_catalog` RPC with a fixed set of 30 queries (`search_queries.json`). Each query lists the product links (`expected_links`) a good result must include. The script prints recall@20 (the share of expected links in the first 20 results) per query and in total. It is read-only: it signs in as a test user and only calls the RPC.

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

`uv run pytest` does not run SQL and does not start Docker. After a database change (anything under `supabase/`), also run the SQL checks:

```
bash supabase/tests/check.sh
```

It needs Docker and no secret. Each script in `supabase/tests/` runs on its own throwaway Postgres, and you can run one script alone, for example `bash supabase/tests/run.sh`. CI runs all of them in the `database` job.

## Logging

Only `main.py` configures logging. Logs go to stderr, so `--json` output on stdout stays valid JSON. Use `-v` for DEBUG. The log file goes to `./logs` by default; change it with `--log-dir DIR` or the `MALL_E_LOG_DIR` environment variable.
