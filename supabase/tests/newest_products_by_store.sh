#!/usr/bin/env bash
# Round trip on a throwaway Postgres 17 in Docker (the hosted major version): schemas, rollback, migration
# (twice), behaviour checks, then 24,000 products to check that a call reads idx_products_listing and does not
# scan the products table. Needs docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
file=20261223140000_newest_products_by_store
name="newest-sql-$$"
trap 'docker rm -f -v "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:17-alpine >/dev/null
until docker exec "$name" pg_isready -U postgres >/dev/null 2>&1; do sleep 1; done
sleep 2
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
psql_ < "$here/stub_supabase.sql"
for f in users stores products; do psql_ < "$sup/schemas/$f.sql" 2>&1 | grep -v NOTICE || true; done
# Older migrations are checked on the state before the list filters.
psql_ -1 < "$sup/rollbacks/20261228120000_size_kids_search_filters.down.sql" 2>&1 | grep -v NOTICE || true
run() { psql_ < "$sup/$1" 2>&1 | grep -v NOTICE || true; }
exists="select count(*) from pg_proc where proname = 'newest_products_by_store'"
want() { [ "$(psql_ -A -c "$1")" = "$2" ] || { echo "FAILED: $3"; exit 1; }; }

run "rollbacks/$file.down.sql"
want "$exists" "0" "rollback removes the function"
run "migrations/$file.sql"
run "migrations/$file.sql"
want "$exists" "1" "migration adds the function"
psql_ < "$here/newest_products_by_store.sql" 2>&1 | grep -v NOTICE

# One block of ids per store, as the scraper writes them, with one very small store and one empty store.
psql_ -c "insert into stores (name) values ('Big'), ('Mid'), ('Small'), ('Tiny'), ('Last'), ('Empty');
insert into products (store, item_name, item_link, price_amount, raw)
select s, 'Item ' || g, 'https://x/n' || g, g % 200, jsonb_build_object('pad', repeat(md5(g::text), 30))
from (select g, case when g <= 12000 then 'Big' when g <= 18000 then 'Mid' when g <= 18400 then 'Small'
  when g <= 18405 then 'Tiny' else 'Last' end as s from generate_series(1, 24000) g) x"
psql_ -c "vacuum analyze products"
want "select count(*) >= 20000 from products" "t" "20,000 or more products"

# Scan counts before and after: all stores, one store, a second page and a filtered call. Each runs 8 times in
# one session, so plpgsql also uses its cached plan.
# seq_scan of products, scans of the store index, entries read from the other indexes, scans of the listing index.
count() { psql_ -A -c "select pg_stat_force_next_flush();
  select (select seq_scan from pg_stat_user_tables where relname = 'products') || ' '
    || (select idx_scan from pg_stat_user_indexes where indexrelname = 'idx_products_store') || ' '
    || (select sum(idx_tup_read) from pg_stat_user_indexes where relname = 'products' and indexrelname not in ('idx_products_listing', 'products_pkey')) || ' '
    || (select idx_scan from pg_stat_user_indexes where indexrelname = 'idx_products_listing')" | tail -1; }
for call in "newest_products_by_store()" "newest_products_by_store(array['Tiny'])" \
  "newest_products_by_store(cursors => '{\"Big\": 11000, \"Last\": 20000}')" \
  "newest_products_by_store(price_max => 100, only_on_sale => false)"; do
  read -r seq bystore other listing <<<"$(count)"
  for _ in $(seq 8); do echo "select count(*) from $call;"; done | psql_ >/dev/null
  read -r seq2 bystore2 other2 listing2 <<<"$(count)"
  [ "$seq2" = "$seq" ] || { echo "FAILED: $call scans the products table"; exit 1; }
  [ "$bystore2" = "$bystore" ] || { echo "FAILED: $call reads idx_products_store and then the table rows"; exit 1; }
  # To estimate a price filter, the planner reads one entry at an end of idx_products_price_amount.
  [ $((other2 - other)) -le 16 ] || { echo "FAILED: $call reads another products index"; exit 1; }
  [ "$listing2" -gt "$listing" ] || { echo "FAILED: $call does not use idx_products_listing"; exit 1; }
done

# Plans for the record: all stores, one store, a second page.
for call in "newest_products_by_store()" "newest_products_by_store(array['Big'])" \
  "newest_products_by_store(cursors => '{\"Big\": 11980, \"Mid\": 17980, \"Small\": 18380, \"Tiny\": 18401, \"Last\": 23980}')"; do
  echo "== $call"
  psql_ -c "load 'auto_explain'; set auto_explain.log_min_duration = 0; set auto_explain.log_nested_statements = on;
    set auto_explain.log_analyze = on; set auto_explain.log_buffers = on; set client_min_messages = log;
    select count(*) from $call" 2>&1 | grep -E "Index (Only )?Scan|Seq Scan|Bitmap|Rows Removed|Heap Fetches|duration" || true
done

run "rollbacks/$file.down.sql"
want "$exists" "0" "rollback removes the function"
echo "NEWEST PRODUCTS BY STORE MIGRATION PASSED"
