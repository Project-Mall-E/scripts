# Mall-E Scripts

This repo contains the `get_store_url_and_tags` pipeline.

When running with `--store-in-database`, the default storage backend is **Supabase**. To use Firestore instead, set `STORAGE_BACKEND=firestore`.

See `get_store_url_and_tags/README.md` for full storage setup details.

Database DDL for the Supabase catalog (tables, RLS, `upsert_product_from_json`, migrations) lives under [`supabase/`](supabase/README.md).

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
