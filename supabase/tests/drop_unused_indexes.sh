#!/usr/bin/env bash
# Round trip on a throwaway Postgres 17 in Docker (the hosted major version): schemas, rollback, migration
# (twice), rollback, migration. Then checks that product_tags lookups by product use the primary key. Needs docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
file=20261223160000_drop_unused_indexes
name="drop-indexes-sql-$$"
trap 'docker rm -f -v "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:17-alpine >/dev/null
until docker exec "$name" pg_isready -U postgres >/dev/null 2>&1; do sleep 1; done
sleep 2
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
psql_ < "$here/stub_supabase.sql"
for f in users stores products; do psql_ < "$sup/schemas/$f.sql" 2>&1 | grep -v NOTICE || true; done
run() { psql_ < "$sup/$1" 2>&1 | grep -v NOTICE || true; }
want() { [ "$(psql_ -A -c "$1")" = "$2" ] || { echo "FAILED: $3"; exit 1; }; }
dropped="select count(*) from pg_indexes where schemaname = 'public' and indexname in ('idx_products_search_vector',
  'idx_products_item_descriptions', 'idx_products_style_group', 'idx_products_item_name', 'idx_product_tags_product')"
defs="select string_agg(indexdef, ';' order by indexname) from pg_indexes where schemaname = 'public'"

want "$dropped" "0" "the schemas do not create the dropped indexes"
schema_defs="$(psql_ -A -c "$defs")"
run "rollbacks/$file.down.sql"
want "$dropped" "5" "rollback creates the five indexes"
run "migrations/$file.sql"
run "migrations/$file.sql"
want "$dropped" "0" "migration drops the five indexes"
want "$defs" "$schema_defs" "migration leaves the same indexes as the schemas"
run "rollbacks/$file.down.sql"
want "$dropped" "5" "rollback after the migration creates them again"
run "migrations/$file.sql"

# 2,000 products with 5 tags each, so the planner has a real choice.
psql_ -c "insert into products (store, item_name, item_link) select 'S', 'Item ' || g, 'https://x/' || g from generate_series(1, 2000) g;
insert into tags (name) select 'tag' || g from generate_series(1, 50) g;
insert into product_tags (product_id, tag_id) select p.id, t.id from products p join tags t on t.id % 10 = p.id % 10"
psql_ -c "vacuum analyze"
plan="$(psql_ -c "explain select tag_id from product_tags where product_id = 1234")"
echo "$plan"
grep -q "product_tags_pkey" <<<"$plan" || { echo "FAILED: lookup by product_id does not use the primary key"; exit 1; }
grep -q "Seq Scan" <<<"$plan" && { echo "FAILED: lookup by product_id scans the table"; exit 1; }
echo "DROP UNUSED INDEXES MIGRATION PASSED"
