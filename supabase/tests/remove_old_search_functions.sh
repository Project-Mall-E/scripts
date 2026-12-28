#!/usr/bin/env bash
# Round trip on a throwaway Postgres 16 in Docker: schemas, rollback (the state before), migration (twice),
# rollback again. Search results must be the same before and after the migration. Needs docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
file=20261223120000_remove_old_search_functions
name="removeold-sql-$$"
trap 'docker rm -f -v "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:16-alpine >/dev/null
until docker exec "$name" pg_isready -U postgres >/dev/null 2>&1; do sleep 1; done
sleep 2
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
psql_ < "$here/stub_supabase.sql"
for f in users stores products; do psql_ < "$sup/schemas/$f.sql" 2>&1 | grep -v NOTICE || true; done
# Older migrations are checked on the state before the list filters.
psql_ -1 < "$sup/rollbacks/20261228120000_size_kids_search_filters.down.sql" 2>&1 | grep -v NOTICE || true
run() { psql_ < "$sup/$1" 2>&1 | grep -v NOTICE || true; }
get() { psql_ -A -c "$1"; }
want() { [ "$(get "$2")" = "$3" ] || { echo "FAILED: $1 (got: $(get "$2"))"; exit 1; }; }
old="select coalesce(string_agg(proname, ',' order by proname), '') from pg_proc where proname in ('search_products','insert_product_from_json')"
may() { echo "select has_function_privilege('$1', 'public.$2', 'execute')"; }
catalog="search_catalog(text,text[],text,text,text[],numeric,numeric,boolean,int,real,bigint)"

psql_ -c "insert into products (store,item_name,item_link,price_amount,color_name) values
  ('ANF','Oxford Shirt','https://x/1',40,'blue'), ('AE','Flannel Shirt','https://x/2',30,'red'),
  ('AE','Linen Trousers','https://x/3',50,'beige'), ('ANF','Tee Shirt','https://x/4',15,'white')"
psql_ -c "insert into product_enrichment (product_id, tags, content_hash, enrichment_model, enrichment_version)
  select id, jsonb_build_object('colour_family', color_name), 'h', 'm', 1 from products"
results="select string_agg(id || ':' || rank, ',' order by rank desc, id desc) from search_catalog('shirt')"
facets="select string_agg(facet || '=' || value || ':' || n, ',' order by facet, value) from search_catalog_facets('shirt')"

run "rollbacks/$file.down.sql"
want "before: both old functions exist" "$old" "insert_product_from_json,search_products"
before="$(get "$results")"; before_facets="$(get "$facets")"
[ -n "$before" ] || { echo "FAILED: no shirt results before the migration"; exit 1; }

run "migrations/$file.sql"
run "migrations/$file.sql"
want "both old functions are gone" "$old" ""
want "same results for shirt" "$results" "$before"
want "same facet counts for shirt" "$facets" "$before_facets"
want "search_path keeps extensions" "select count(*) from pg_proc where proname in ('search_catalog','search_catalog_facets') and array_to_string(proconfig, ';') like '%search_path=public, extensions, pg_catalog%'" "2"
want "authenticated may search" "$(may authenticated "$catalog")" "t"
want "anon may not search" "$(may anon "$catalog")" "f"

# Only the first 50 entries of a filter list count: a match in place 50 is found, one in place 51 is not.
list() { echo "array_fill('none'::text, array[$1]) || '$2'::text"; }
for fn in search_catalog search_catalog_facets; do
  want "$fn reads store 50" "select count(*) > 0 from $fn('shirt', stores => $(list 49 AE))" "t"
  want "$fn reads colour 50" "select count(*) > 0 from $fn('shirt', colours => $(list 49 red))" "t"
done
want "store 51 is ignored" "select count(*) from search_catalog('shirt', stores => $(list 50 AE))" "0"
want "colour 51 is ignored" "select count(*) from search_catalog('shirt', colours => $(list 50 red))" "0"
want "facets ignore store 51" "select count(*) from search_catalog_facets('shirt', stores => $(list 50 AE)) where facet <> 'store'" "0"
want "facets ignore colour 51" "select count(*) from search_catalog_facets('shirt', colours => $(list 50 red)) where facet <> 'colour'" "0"
want "a nested list is capped too" "select count(*) from search_catalog('shirt', stores => array[$(list 50 AE)])" "0"
want "an empty list still matches nothing" "select count(*) from search_catalog('shirt', stores => '{}')" "0"

run "rollbacks/$file.down.sql"
want "rollback restores both functions" "$old" "insert_product_from_json,search_products"
want "rollback removes the cap" "select count(*) > 0 from search_catalog('shirt', stores => $(list 50 AE))" "t"
want "search_products works" "select count(*) from search_products('shirt')" "3"
want "authenticated may call search_products" "$(may authenticated 'search_products(text,int)')" "t"
want "anon may not call search_products" "$(may anon 'search_products(text,int)')" "f"
want "service_role may insert" "$(may service_role 'insert_product_from_json(jsonb)')" "t"
want "authenticated may not insert" "$(may authenticated 'insert_product_from_json(jsonb)')" "f"
# Source checksums of the restored functions, to compare with the hosted database before the deploy.
get "select proname || ' ' || md5(prosrc) from pg_proc where proname in ('search_products','insert_product_from_json','search_catalog','search_catalog_facets') order by 1"
echo "REMOVE OLD SEARCH FUNCTIONS MIGRATION PASSED"
