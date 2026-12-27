#!/usr/bin/env bash
# Throwaway Postgres 16 in Docker: products with model-only filter values, then the dry run, the migration,
# saves and tagger writes after it, and the rollback. Needs docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
m=20261227170000_gender_facet_from_store_tags
name="gender-facet-sql-$$"
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:16-alpine >/dev/null
until docker exec "$name" pg_isready -U postgres >/dev/null 2>&1; do sleep 1; done
sleep 2
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
get() { psql_ -A -c "$1" | tr -d '[:space:]'; }
want() { [ "$(get "$1")" = "$2" ] || { echo "FAILED: $3 (got $(psql_ -A -c "$1"))"; exit 1; }; }
psql_ < "$here/stub_supabase.sql"
for f in users stores products; do psql_ < "$sup/schemas/$f.sql" 2>&1 | grep -v NOTICE || true; done
migrate() { psql_ -1 < "$sup/migrations/$m.sql" >/dev/null; }
rollback() { psql_ -1 < "$sup/rollbacks/$m.down.sql" >/dev/null; }
rollback   # the functions as they were before

# item N, store, and the tags of its one category page as "Tag,Tag" (empty: no category page).
item() {
  local n="$1" store="$2" tags="$3" price="${4:-10}" q="" cats=""
  [ -n "$tags" ] && q="\"${tags//,/\",\"}\""
  [ -n "$tags" ] && cats=",\"categories\":[{\"url\":\"https://c/$n\",\"tags\":[$q]}]"
  echo "{\"item_link\":\"https://x/$n\",\"store\":\"$store\",\"item_name\":\"Item $n\",\"price\":\"\$$price\",\"tags\":[$q]$cats}"
}
save() { psql_ -c "select upsert_product_from_json('$1'::jsonb)" >/dev/null; }
pid() { echo "(select id from products where item_link='https://x/$1')"; }
model() { # item, gender (empty: none)
  local g=""; [ -n "$2" ] && g="\"gender\":\"$2\","
  psql_ -c "insert into product_enrichment (product_id, content_hash, tags, search_terms, enrichment_model, enrichment_version)
    values ($(pid "$1"), 'h', '{$g\"category\":\"tops\",\"colour_family\":\"red\"}', array[]::text[], 'm', 1)
    on conflict (product_id) do update set tags = excluded.tags" >/dev/null
}
facets() { get "select array_to_string(facets, ',') from products where item_link='https://x/$1'"; }
is() { [ "$(facets "$1")" = "$2" ] || { echo "FAILED: $3 (got $(facets "$1"))"; exit 1; }; }
rest="category:tops,colour:red"

save "$(item 1 S1 Womens,Tops)"                 # store tag only
save "$(item 2 S1 Tops)";        model 2 mens   # model only
save "$(item 3 S1 Womens)";      model 3 womens # both the same
save "$(item 4 S1 Mens)";        model 4 womens # both different
save "$(item 5 S2 Womens,Mens)"; model 5 kids   # two store tags
save "$(item 6 S2 Unisex)"                      # unisex
save "$(item 7 S2 Tops)";        model 7 ""     # no gender
save "$(item 8 S2 Kids)";        model 8 ""
save "$(item 9 S3 "")";          model 9 unisex # unisex from the model
is 1 "" "old rule ignores the store tag"
is 4 "gender:womens,$rest" "old rule uses the model"
snap="select md5(string_agg(id||':'||array_to_string(facets, ',')||':'||updated_at, ';' order by id)) from products"
values="select string_agg(id||':'||array_to_string(facets, ','), ';' order by id) from products"
before=$(get "$snap")

dry=$(sed -n '/^-- dry-run:start$/,/^-- dry-run:end$/p' "$sup/migrations/$m.sql" | sed '1d;$d;s/^-- //' | psql_ -A | grep .)
[ "$dry" = $'S1|4|3|4|2\nS2|4|1|3|3\nS3|1|1|1|1' ] || { echo "FAILED: dry run (got $dry)"; exit 1; }
want "$snap" "$before" "dry run changes nothing"

stamps="select string_agg(updated_at::text, ',' order by id) from products"
at=$(get "$stamps")
migrate
want "$stamps" "$at" "backfill does not move updated_at"
want "select tgenabled from pg_trigger where tgname='trg_products_set_updated_at'" O "updated_at trigger is on again"
is 1 gender:womens "store tag only"
is 2 "gender:mens,$rest" "model only"
is 3 "gender:womens,$rest" "both the same"
is 4 "gender:mens,$rest" "store wins over the model"
is 5 "gender:womens,gender:mens,$rest" "two store tags"
is 6 "gender:womens,gender:mens,gender:unisex" "unisex"
is 7 "$rest" "no gender"
is 8 "gender:kids,$rest" "kids"
is 9 "gender:womens,gender:mens,gender:unisex,$rest" "unisex from the model"

found() { get "select coalesce(string_agg(right(item_name, 1), ',' order by item_name), '') from search_catalog('', gender => '$1', page_size => 100)"; }
for pair in womens:1,3,5,6,9 mens:2,4,5,6,9 unisex:6,9 kids:8; do
  [ "$(found "${pair%:*}")" = "${pair#*:}" ] || { echo "FAILED: ${pair%:*} filter (got $(found "${pair%:*}"))"; exit 1; }
done
want "select string_agg(value||'='||n, ',' order by value) from search_catalog_facets('') where facet='gender'" kids=1,mens=5,unisex=2,womens=5 "facet counts"

# The tagger writes later: the store tag still wins.
model 4 kids;  is 4 "gender:mens,$rest" "a new model value does not beat the store"
model 2 womens; is 2 "gender:womens,$rest" "a new model value counts without a store tag"

# A scrape that changes the tags changes the filter value.
save "$(item 1 S1 Mens,Tops)";  is 1 gender:mens "new tags on the next scrape"
save "$(item 8 S2 Unisex)";     is 8 "gender:womens,gender:mens,gender:unisex,$rest" "kids to unisex"
# A product without category pages takes the payload tags.
save '{"item_link":"https://x/10","store":"S3","item_name":"Item 10","tags":["Kids"]}'
is 10 gender:kids "new product with payload tags only"
# A changed item name fires the old trigger and the sync: the value stays right.
save "$(item 6 S2 Unisex 12)"; is 6 "gender:womens,gender:mens,gender:unisex" "a new price keeps the value"

# The same tags do not write the row.
row="select ctid::text||xmin::text from products where item_link='https://x/5'"
was=$(get "$row")
psql_ -c "select sync_product_tags($(pid 5))" >/dev/null
want "$row" "$was" "sync with the same tags does not write the product"

# Safe twice.
was=$(get "select string_agg(xmin::text, ',' order by id) from products")
migrate
want "select string_agg(xmin::text, ',' order by id) from products" "$was" "a second run writes no row"
for r in anon authenticated; do
  want "select has_function_privilege('$r','public.product_search_facets(public.products)','execute')" f "$r has no facet function"
  want "select has_function_privilege('$r','public.sync_product_tags(bigint)','execute')" f "$r may not sync"
done

# Rollback: model values only, for every product.
rollback
is 1 "" "rollback drops the store value"
is 4 "gender:kids,$rest" "rollback gives the model value"
is 5 "gender:kids,$rest" "rollback two store tags"
save "$(item 1 S1 Womens)"; is 1 "" "old sync does not refresh"
# On the untouched fixture the rollback gives exactly the old values.
psql_ -c "truncate products cascade" >/dev/null
save "$(item 1 S1 Womens,Tops)"; save "$(item 4 S1 Mens)"; model 4 womens
old=$(get "$values"); migrate; rollback
want "$values" "$old" "rollback gives the old values back"
echo "GENDER FACET FROM STORE TAGS PASSED"
