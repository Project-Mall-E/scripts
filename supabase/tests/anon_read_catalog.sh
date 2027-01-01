#!/usr/bin/env bash
# Signed-out access to the catalog on a throwaway Postgres 17 in Docker with the default privileges of a
# Supabase project: the declarative schema, then rollback (the state before), migration (twice) and rollback.
# Needs docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
file=20261231130000_anon_read_catalog
name="anon-sql-$$"
trap 'docker rm -f -v "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:17-alpine >/dev/null
# -h: the server that runs during initdb listens on the socket only.
until docker exec "$name" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do sleep 1; done
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
apply() { local out; out="$(psql_ -1 < "$sup/$1" 2>&1)" || { echo "FAILED: $1"; echo "$out"; exit 1; }; }
psql_ < "$here/stub_supabase.sql"
psql_ <<'SQL'
alter role service_role bypassrls;
grant usage on schema public, auth to anon, authenticated, service_role;
alter default privileges for role postgres in schema public grant all on tables to anon, authenticated, service_role;
alter default privileges for role postgres in schema public grant all on sequences to anon, authenticated, service_role;
alter default privileges for role postgres in schema public grant all on functions to anon, authenticated, service_role;
SQL
# The second run shows that the schema files keep the rights when they run again.
for _ in 1 2; do
  for f in users stores products saved_items shop_now_taps; do apply "schemas/$f.sql"; done
done
psql_ >/dev/null <<'SQL'
set role service_role;
select public.upsert_product_from_json('{"store":"AE","item_name":"Linen Shirt","item_link":"https://x/1","price_amount":"30","tags":["Womens","linen"],"category_url":"https://x/c","images":[{"url":"https://x/1.jpg"}]}');
select public.upsert_product_from_json('{"store":"ANF","item_name":"Wool Coat","item_link":"https://x/2","price_amount":"90","original_price_amount":"120","tags":["Mens"]}');
insert into public.product_enrichment (product_id, tags, content_hash, enrichment_model, enrichment_version)
  select id, '{"colour_family":"blue"}', 'h', 'm', 1 from public.products where item_link = 'https://x/1';
SQL
# This checks the state before the narrow search table, which has its own check (search_narrow_table.sh).
apply rollbacks/20270101200000_feed_from_search_copy.down.sql
apply rollbacks/20270101160000_search_narrow_table.down.sql

get() { psql_ -A -c "$1"; }
want() { local got; got="$(get "$2")"; [ "$got" = "$3" ] || { echo "FAILED: $1 (got: $got)"; exit 1; }; }
# Runs one statement as a role, inside a transaction that is undone. Prints "ok" or "denied".
try() {
  local out
  if out="$(psql_ -c "begin; set local role $1; $2; rollback;" 2>&1)"; then echo ok
  elif grep -qE "permission denied|violates row-level security" <<<"$out"; then echo denied
  else echo "error: $out"; fi
}
expect() { local got; got="$(try "$1" "$2")"; [ "$got" = "$3" ] || { echo "FAILED: $1: $2 (want $3, got $got)"; exit 1; }; }

# The calls of the app, with and without the list filters, a typo and a synonym path.
calls=(
  "select * from public.search_catalog('shirt')"
  "select * from public.search_catalog('')"
  "select * from public.search_catalog('tee')"
  "select * from public.search_catalog('shrit')"
  "select * from public.search_catalog('', genders => array['womens'], match_mode => 'prefer')"
  "select * from public.search_catalog('shirt', stores => array['AE'], sizes => '[{\"section\":\"womens\",\"sizes\":[\"letter:m\"]}]', match_mode => 'prefer')"
  "select * from public.search_catalog_facets('')"
  "select * from public.search_catalog_facets('coat', size_ranges => array['plus'], only_on_sale => true)"
  "select * from public.shuffled_products_by_store(1)"
  "select * from public.shuffled_products_by_store(1, recent_pool => 5, kids_sections => array['boys'], genders => array['mens'])"
  "select name, domain from public.stores order by name"
  "select sizes, size_ranges from public.products where item_link = 'https://x/1'"
  "select item_link, item_name, item_image_link, item_image_links, item_descriptions, store, price_text, price_amount, original_price_amount, on_sale, color_name, style_group_id from public.products where item_link in ('https://x/1')"
  "select p.item_link, t.id, t.name from public.products p join public.product_tags pt on pt.product_id = p.id join public.tags t on t.id = pt.tag_id order by 1, 2"
)
answers() { for q in "${calls[@]}"; do echo "# $q"; psql_ -A -c "set client_min_messages = warning" -c "set role $1" -c "$q"; done; }

writes_denied() {  # $1 = label
  local t col
  for t in products product_tags product_categories product_images product_enrichment tags search_synonyms stores \
    profiles store_favorites product_favorites lists list_items shop_now_taps; do
    want "$1: anon cannot write $t" "select has_table_privilege('anon', 'public.$t', 'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN') or has_any_column_privilege('anon', 'public.$t', 'INSERT,UPDATE,REFERENCES')" "f"
    col=$(get "select attname from pg_attribute where attrelid = 'public.$t'::regclass and attnum > 0 and attgenerated = '' and attidentity = '' and not attisdropped order by attnum limit 1")
    expect anon "insert into public.$t ($col) select $col from public.$t" denied
    expect anon "update public.$t set $col = $col" denied
    expect anon "delete from public.$t" denied
    expect anon "truncate public.$t cascade" denied
  done
  for t in profiles store_favorites product_favorites lists list_items; do
    want "$1: anon cannot read $t" "select has_any_column_privilege('anon', 'public.$t', 'SELECT')" "f"
    expect anon "select * from public.$t" denied
  done
  for t in product_categories product_images products_with_tags shop_now_taps; do
    expect anon "select * from public.$t" denied
  done
  expect anon "select public.upsert_product_from_json('{}')" denied
  expect anon "select public.upsert_products_from_json(array['{}'::jsonb])" denied
  expect anon "select * from public.newest_products_by_store()" denied
}

check_open() {  # $1 = label
  local column
  diff <(answers authenticated) <(answers anon) || { echo "FAILED: $1: anon and signed-in results differ"; exit 1; }
  for column in raw description brand sku material list_price sale_price in_stock currency pdp_fetched_at search_vector created_at updated_at; do
    expect anon "select $column from public.products" denied
  done
  expect anon "select * from public.products" denied
  expect anon "select content_hash from public.product_enrichment" denied
  writes_denied "$1"
  want "$1: anon statement timeout" "select array_to_string(rolconfig, ',') from pg_roles where rolname = 'anon'" "statement_timeout=6s"
}

check_closed() {  # $1 = label
  local q
  for q in "${calls[@]}"; do expect anon "$q" denied; expect authenticated "$q" ok; done
  writes_denied "$1"
  want "$1: no anon policy is left" "select count(*) from pg_policies where 'anon' = any (roles)" "0"
  expect anon "select public.count_shop_now_tap('https://x/1')" ok
}

check_open schema
signed_in="$(answers authenticated)"
grep -q 'Linen Shirt' <<<"$signed_in" || { echo "FAILED: the test data does not show"; exit 1; }

apply "rollbacks/$file.down.sql"
check_closed "before"
[ "$(answers authenticated)" = "$signed_in" ] || { echo "FAILED: signed-in results differ without the grants"; exit 1; }
apply "migrations/$file.sql"
apply "migrations/$file.sql"
check_open migration
[ "$(answers authenticated)" = "$signed_in" ] || { echo "FAILED: the migration changed signed-in results"; exit 1; }
apply "rollbacks/$file.down.sql"
check_closed "rollback"
echo "ANON READ CATALOG MIGRATION PASSED"
