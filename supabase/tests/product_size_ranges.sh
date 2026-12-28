#!/usr/bin/env bash
# Throwaway Postgres 16 in Docker: size_ranges and sizes through the single and batch save, pages that come
# and go, rollback and a second run of the migration. Needs docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
m=20261227200000_product_size_ranges
name="size-ranges-sql-$$"
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:16-alpine >/dev/null
until docker exec "$name" pg_isready -U postgres >/dev/null 2>&1; do sleep 1; done
sleep 2
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
get() { psql_ -A -c "$1" | tr -d '[:space:]'; }
want() { [ "$(get "$1")" = "$2" ] || { echo "FAILED: $3 (got $(psql_ -A -c "$1"))"; exit 1; }; }
psql_ < "$here/stub_supabase.sql"
for f in users stores products; do psql_ < "$sup/schemas/$f.sql" 2>&1 | grep -v NOTICE || true; done
# Older migrations are checked on the state before the list filters.
psql_ -1 < "$sup/rollbacks/20261228120000_size_kids_search_filters.down.sql" 2>&1 | grep -v NOTICE || true
migrate() { psql_ -1 < "$sup/migrations/$m.sql" 2>&1 | grep -v NOTICE || true; }
rollback() { psql_ -1 < "$sup/rollbacks/$m.down.sql" 2>&1 | grep -v NOTICE || true; }

# Rollback to the state before, then deploy: the same path as hosted.
rollback
want "select count(*) from information_schema.columns where column_name in ('size_ranges','sizes','size_ranges_from_sizes')" 0 "rollback drops the columns"
psql_ -c "select upsert_product_from_json('{\"item_link\":\"https://x/old\",\"store\":\"S\",\"item_name\":\"Old\"}')" >/dev/null
# Saved by the new scraper before the deploy: the same save afterwards must still fill the columns.
early='{"item_link":"https://x/early","store":"S","item_name":"Early","size_ranges":["petite"],"sized_ranges":[],"sizes":[],"categories":[{"url":"https://c/tall","tags":[],"size_ranges":["tall"]}]}'
psql_ -c "select upsert_product_from_json('$early'::jsonb)" >/dev/null
migrate
psql_ -c "select upsert_product_from_json('$early'::jsonb)" >/dev/null
want "select array_to_string(size_ranges,',') from products where item_link='https://x/early'" petite,tall "saved before the deploy"
migrate
want "select array_to_string(size_ranges,',') from products where item_link='https://x/early'" petite,tall "a second run keeps the values"
want "select size_ranges::text||sizes::text from products where item_link='https://x/old'" '{}[]' "a saved product starts with nothing"

# item N NAME_RANGES PAGE... where PAGE is "path:range,range".
item() {
  local n="$1" own="$2" cats="" c r; shift 2
  [ -n "$own" ] && own="\"${own//,/\",\"}\""
  for c in "$@"; do
    r="${c#*:}"; [ -n "$r" ] && r="\"${r//,/\",\"}\""
    cats+="{\"url\":\"https://c/${c%%:*}\",\"tags\":[],\"size_ranges\":[$r]},"
  done
  echo "{\"item_link\":\"https://x/$n\",\"store\":\"S\",\"item_name\":\"Item $n\",\"size_ranges\":[$own],\"categories\":[${cats%,}]}"
}
single() { psql_ -c "select upsert_product_from_json('$1'::jsonb)" >/dev/null; }
batch() { psql_ -c "select upsert_products_from_json(array['$1'::jsonb])" >/dev/null; }
ranges() { want "select array_to_string(size_ranges,',') from products where item_link='https://x/$1'" "$2" "$3"; }
age() { psql_ -c "update product_categories set last_seen = now() - interval '$3 days' where category_url='https://c/$2' and product_id=(select id from products where item_link='https://x/$1')" >/dev/null; }
sizes='[{"label":"2X","system":"letter","value":"2X","in_stock":true}]'
with_sizes() { echo "${1%\}},\"sizes\":$2,\"sized_ranges\":[$3]}"; }

n=0
for save in single batch; do
  n=$((n + 1))
  # a normal page and a plus page: both count, whatever the order of the saves
  $save "$(item p$n '' plus:plus all:)"
  $save "$(item p$n '' all:)"
  ranges p$n plus "$save: plus page"
  $save "$(item q$n '' petite:petite tall:tall)"
  ranges q$n petite,tall "$save: two range pages"
  $save "$(item n$n maternity,nonsense all:)"
  ranges n$n maternity "$save: range from the name, unknown words dropped"
  $save "$(item e$n '' all:)"
  ranges e$n '' "$save: no range is empty, not standard"

  $save "$(with_sizes "$(item s$n '' all:)" "$sizes" '"plus"')"
  ranges s$n plus "$save: range from sizes"
  want "select sizes = '$sizes'::jsonb from products where item_link='https://x/s$n'" t "$save: sizes stored"
  $save "$(item s$n '' all:)"
  ranges s$n plus "$save: a save without sizes keeps them"
  want "select sizes = '$sizes'::jsonb from products where item_link='https://x/s$n'" t "$save: sizes kept"
  $save "$(with_sizes "$(item s$n '' all:)" "${sizes/true/false}" '')"
  ranges s$n '' "$save: sold out sizes count as a change"

  # The product leaves the plus page: the row gets old, and the next save removes the range.
  age p$n plus 45
  $save "$(item p$n '' all:)"
  ranges p$n plus "$save: unchanged save within 7 days changes nothing"
  age p$n all 8
  $save "$(item p$n '' all:)"
  ranges p$n '' "$save: left the plus page"
  # The same page now states another range.
  $save "$(item q$n '' petite:maternity)"; age q$n tall 45; age q$n petite 0
  psql_ -c "select sync_product_tags(id) from products where item_link='https://x/q$n'" >/dev/null
  ranges q$n maternity "$save: changed page range"
done

# A first save with only the new fields is a change to a product saved before them.
single '{"item_link":"https://x/old","store":"S","item_name":"Old","size_ranges":["petite"],"sizes":[]}'
ranges old petite "new fields count as a change"
if psql_ -c "update products set size_ranges='{huge}'" >/dev/null 2>&1; then echo "FAILED: unknown range accepted"; exit 1; fi
for r in anon authenticated; do
  for f in 'sync_product_size_ranges(bigint)' 'sync_product_tags(bigint)' 'upsert_product_from_json(jsonb)' 'json_size_ranges(jsonb)'; do
    want "select has_function_privilege('$r','public.$f','execute')" f "$r may not run $f"
  done
done
want "select has_function_privilege('service_role','public.upsert_product_from_json(jsonb)','execute')" t "service_role may save"

rollback
single "$(item after plus plus:plus)"
want "select count(*) from pg_proc where proname in ('sync_product_size_ranges','json_size_ranges')" 0 "rollback drops the functions"
migrate
echo "PRODUCT SIZE RANGES PASSED"
