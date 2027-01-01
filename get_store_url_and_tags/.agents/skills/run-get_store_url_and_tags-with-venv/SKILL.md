---
name: run-get_store_url_and_tags-with-venv
description: Run the `get_store_url_and_tags` program and create or reuse the project `.venv` virtual environment. Use when the user asks how to execute the pipeline or how to set up dependencies in this repository.
---

# Run `get_store_url_and_tags` with `.venv`

## Set up

Follow [Setup](../../../README.md#setup) in the package README. `uv sync` makes `.venv` at the repo root, and `uv run <command>` uses it, so you do not need to activate it. Run `uv sync` again when `uv.lock` changes.

## Run

From the repo root:

```bash
uv run mall-e-scrape --stores AmericanEagle --max-urls-per-shop 1
```

The options are in [How to Use](../../../README.md#1-how-to-use) and [Config Options](../../../README.md#2-config-options). A run without `--stores` reads every enabled store and takes a long time. Do not add `--store-in-database` unless the owner asks: it writes to the database.

## Tests

See [Development checks](../../../../README.md#development-checks).
