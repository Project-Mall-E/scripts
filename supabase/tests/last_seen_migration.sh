#!/usr/bin/env bash
# Round trip on a throwaway Postgres 17 in Docker: schemas, rollback (column gone, search still works),
# then the migration (old rows get last_seen_at = updated_at, old rows stay visible, view and search filter).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
name="lastseen-sql-$$"
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:17-alpine >/dev/null
until docker exec "$name" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do sleep 1; done
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
psql_ < "$here/stub_supabase.sql"
for f in users stores products; do psql_ < "$sup/schemas/$f.sql" 2>&1 | sed '/NOTICE/d'; done
# Older migrations are checked on the state before the narrow search table and the list filters.
psql_ -1 < "$sup/rollbacks/20270101200000_feed_from_search_copy.down.sql" 2>&1 | sed '/NOTICE/d'
psql_ -1 < "$sup/rollbacks/20270101160000_search_narrow_table.down.sql" 2>&1 | sed '/NOTICE/d'
psql_ -1 < "$sup/rollbacks/20261228120000_size_kids_search_filters.down.sql" 2>&1 | sed '/NOTICE/d'
psql_ < "$sup/rollbacks/20261220130000_products_last_seen_at.down.sql" 2>&1 | sed '/NOTICE/d'
want() { [ "$(psql_ -A -c "$1" | tr -d '[:space:]')" = "$2" ] || { echo "FAILED: $3"; exit 1; }; }
want "select count(*) from information_schema.columns where table_name='products' and column_name='last_seen_at'" 0 "rollback drops the column"
psql_ -c "insert into products (store,item_name,item_link) values ('S','Old Red Shirt','https://x/old')"
want "select count(*) from search_catalog('red')" 1 "search works after rollback"
psql_ -c "alter table products disable trigger trg_products_set_updated_at; update products set updated_at = now() - interval '40 days'; alter table products enable trigger trg_products_set_updated_at"
psql_ < "$sup/migrations/20261220130000_products_last_seen_at.sql" 2>&1 | sed '/NOTICE/d'
# The old row got last_seen_at = updated_at (40 days ago), so it is hidden, but still in the table.
want "select count(*) from products" 1 "stale row stays"
want "select count(*) from search_catalog('red')" 0 "stale row hidden from search"
want "select count(*) from products_with_tags" 0 "stale row hidden from view"
psql_ -c "select public.upsert_product_from_json('{\"item_link\":\"https://x/old\",\"store\":\"S\",\"item_name\":\"Old Red Shirt\"}'::jsonb)" >/dev/null
want "select count(*) from search_catalog('red')" 1 "upsert shows it again"
# Migration twice is safe.
psql_ < "$sup/migrations/20261220130000_products_last_seen_at.sql" 2>&1 | sed '/NOTICE/d'
echo "LAST SEEN MIGRATION ROUND TRIP PASSED"
