# Mall-E Scripts: notes for agents

Read this before you run anything.

- **Running the stores:** follow "Running the stores (short-term setup)" in `README.md`. Do not run `mall-e-scrape` with no `--stores` filter: Abercrombie would take hours.
- **Tests and lint:** see "Development checks" in `README.md`.
- **Never read or print `.env` files** or any credential. Do not add proxies, change user agents or switch browser mode to get past a bot check: a block is a result to record, not a puzzle to solve.
- **Database changes:** schema changes to the hosted database go through migration files under `supabase/migrations/`, each with a rollback in `supabase/rollbacks/`. A migration that recreates `search_catalog` or `search_catalog_facets` must keep `extensions` on the function's `search_path` (`public, extensions, pg_catalog`), because `pg_trgm` lives there on hosted Supabase.
- **Commits:** end the message with the `Co-Authored-By` trailer your tool gives you.
