# Mall-E Scripts

This repo contains the `get_store_url_and_tags` pipeline.

When running with `--store-in-database`, the default storage backend is **Supabase**. To use Firestore instead, set `STORAGE_BACKEND=firestore`.

See `get_store_url_and_tags/README.md` for full storage setup details.

Database DDL for the Supabase catalog (tables, RLS, `upsert_product_from_json`, migrations) lives under [`supabase/`](supabase/README.md).

## Development checks

```
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
uv run pre-commit install   # run ruff on every commit
```
