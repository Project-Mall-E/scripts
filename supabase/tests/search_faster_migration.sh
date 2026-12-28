#!/usr/bin/env bash
# Round trip on a throwaway Postgres 16 in Docker: schemas, rollback, migration (twice), then the search
# checks on the migrated database. Also checks that an empty search does not read the table rows. Needs docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
file=20261222160000_search_catalog_faster
name="searchfast-sql-$$"
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:16-alpine >/dev/null
until docker exec "$name" pg_isready -U postgres >/dev/null 2>&1; do sleep 1; done
sleep 2
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
psql_ < "$here/stub_supabase.sql"
for f in users stores products; do psql_ < "$sup/schemas/$f.sql" 2>&1 | grep -v NOTICE || true; done
# Older migrations are checked on the state before the list filters.
psql_ -1 < "$sup/rollbacks/20261228120000_size_kids_search_filters.down.sql" 2>&1 | grep -v NOTICE || true
want() { [ "$(psql_ -A -c "$1" | tr -d '[:space:]')" = "$2" ] || { echo "FAILED: $3"; exit 1; }; }
indexes="select string_agg(indexname, ',' order by indexname) from pg_indexes where indexname in ('idx_products_created_at','idx_products_last_seen_at','idx_products_listing')"
psql_ < "$sup/rollbacks/$file.down.sql" 2>&1 | grep -v NOTICE || true
want "$indexes" "idx_products_last_seen_at" "rollback restores the old index"
psql_ < "$sup/migrations/$file.sql" 2>&1 | grep -v NOTICE || true
psql_ < "$sup/migrations/$file.sql" 2>&1 | grep -v NOTICE || true
want "$indexes" "idx_products_created_at,idx_products_listing" "migration swaps the indexes"
psql_ < "$here/search_catalog.sql" 2>&1 | grep -v NOTICE
# Wide rows, like the real ones (the scraper payload is stored in raw).
psql_ -c "insert into products (store,item_name,item_link,raw) select 'S', 'Item ' || g, 'https://x/n' || g, jsonb_build_object('pad', repeat(md5(g::text), 30)) from generate_series(1,5000) g"
psql_ -c "vacuum analyze products"
# The index-only scan count of idx_products_listing must move when the two functions run with an empty query.
used() { psql_ -A -c "select pg_stat_force_next_flush(); select idx_scan from pg_stat_user_indexes where indexrelname = 'idx_products_listing'" | tail -1; }
for call in "search_catalog('')" "search_catalog_facets('')"; do
  before="$(used)"
  psql_ -c "select count(*) from $call" >/dev/null
  [ "$(used)" -gt "$before" ] || { echo "FAILED: $call does not use idx_products_listing"; exit 1; }
done
echo "SEARCH FASTER MIGRATION ROUND TRIP PASSED"
