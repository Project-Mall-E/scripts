#!/usr/bin/env bash
# Throwaway Postgres 16 in Docker: rows saved by the old function, then the dry run, the repair, saves with the
# new function, and the rollback. Needs docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
m=20261226220000_remove_wrong_product_tags
name="tag-repair-sql-$$"
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:16-alpine >/dev/null
until docker exec "$name" pg_isready -U postgres >/dev/null 2>&1; do sleep 1; done
sleep 2
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
get() { psql_ -A -c "$1" | tr -d '[:space:]'; }
want() { [ "$(get "$1")" = "$2" ] || { echo "FAILED: $3 (got $(psql_ -A -c "$1"))"; exit 1; }; }
psql_ < "$here/stub_supabase.sql"
for f in users stores products; do psql_ < "$sup/schemas/$f.sql" 2>&1 | grep -v NOTICE || true; done
migrate() { psql_ -1 < "$sup/migrations/$m.sql" 2>&1; }
rollback() { psql_ -1 < "$sup/rollbacks/$m.down.sql" 2>&1 | grep -v NOTICE || true; }
rollback   # the function and view as they were before

# item N of store: tags of the product, and its category pages as "page:Tag,Tag" words.
item() {
  local n="$1" store="$2" tags="$3" cats="" c t; shift 3
  for c in "$@"; do
    t="${c#*:}"; [ -n "$t" ] && t="\"${t//,/\",\"}\""
    cats+="{\"url\":\"https://c/${c%%:*}\",\"tags\":[$t]},"
  done
  echo "{\"item_link\":\"https://x/$n\",\"store\":\"$store\",\"item_name\":\"Item $n\",\"tags\":[\"${tags//,/\",\"}\"],\"categories\":[${cats%,}]}"
}
save() { psql_ -c "select upsert_product_from_json('$1'::jsonb)" >/dev/null; }
tags() { get "select coalesce(string_agg(t.name,',' order by t.name),'') from product_tags pt join tags t on t.id=pt.tag_id join products p on p.id=pt.product_id where p.item_link='https://x/$1'"; }
view_tags() { get "select coalesce(string_agg(e->>'name',',' order by e->>'name'),'') from products_with_tags v cross join jsonb_array_elements(v.tags) e where v.item_link='https://x/$1'"; }
is() { [ "$(tags "$1")" = "$2" ] || { echo "FAILED: $3 (got $(tags "$1"))"; exit 1; }; }
age() { psql_ -c "update product_categories set last_seen = now() - interval '$3 days' where category_url='https://c/$2' and product_id=(select id from products where item_link='https://x/$1')" >/dev/null; }

# 1: a corrected rule. The first save gave Dresses, the second one Pants: the old function kept both.
save "$(item 1 S1 Dresses dress-pants:Dresses)"; save "$(item 1 S1 Pants dress-pants:Pants)"
is 1 Dresses,Pants "old function keeps the wrong tag"
# 2: two pages, and one wrong tag.
save "$(item 2 S1 Tops,Womens,Shoes tops:Tops women:Womens)"
# 3: no category page. 4: a page that gives no tag.
save '{"item_link":"https://x/3","store":"S1","item_name":"Item 3","tags":["Dresses"]}'
save "$(item 4 S1 Mens all:)"
# 5: the store took the product off one page 40 days before the other page was last seen.
save "$(item 5 S2 Jeans,Sale jeans:Jeans sale:Sale)"; age 5 sale 40
# 6: the whole store was last scraped long ago: both pages still count. 7: a page tag is missing.
save "$(item 6 S2 Hats,Bags hats:Hats bags:Bags)"; age 6 hats 200; age 6 bags 205
save "$(item 7 S2 Socks socks:Socks,Kids)"
snap="select md5(coalesce(string_agg(product_id||':'||tag_id, ',' order by product_id, tag_id),'')) from product_tags"
before=$(get "$snap")

# The dry run changes nothing and counts per store. Added for S2: Kids on item 7.
dry=$(sed -n '/^-- dry-run:start$/,/^-- dry-run:end$/p' "$sup/migrations/$m.sql" | psql_ -A | grep .)
[ "$dry" = $'S1|2|0|2\nS2|1|1|2' ] || { echo "FAILED: dry run (got $dry)"; exit 1; }
want "$snap" "$before" "dry run changes nothing"

out=$(migrate); [[ $out == *"removed 3 tags, added 1"* ]] || { echo "FAILED: repair ($out)"; exit 1; }
is 1 Pants "wrong tag removed"
is 2 Tops,Womens "two pages keep both tags"
is 3 Dresses "no category page: unchanged"
is 4 Mens "pages without tags: unchanged"
is 5 Jeans "old page does not count"
is 6 Bags,Hats "age is relative to the newest page"
is 7 Kids,Socks "missing tag added"
[ "$(view_tags 5)" = Jeans ] || { echo "FAILED: view brings back the old page tag (got $(view_tags 5))"; exit 1; }
[ "$(view_tags 6)" = Bags,Hats ] || { echo "FAILED: view tags (got $(view_tags 6))"; exit 1; }
want "select count(*) filter (where action='removed')||'/'||count(*) filter (where action='added') from product_tags_repair_backup" 3/1 "backup rows"
for r in anon authenticated; do
  want "select has_table_privilege('$r','public.product_tags_repair_backup','select,insert,update,delete')" f "$r has no backup rights"
  want "select has_function_privilege('$r','public.sync_product_tags(bigint)','execute')" f "$r may not sync"
  want "select has_function_privilege('$r','public.upsert_product_from_json(jsonb)','execute')" f "$r may not save"
done
want "select has_function_privilege('service_role','public.upsert_product_from_json(jsonb)','execute')" t "service_role may save"
psql_ -c "grant select on products_with_tags to authenticated; set role authenticated; select count(*) from products_with_tags" >/dev/null

# Safe twice.
out=$(migrate); [[ $out == *"nothing to do"* ]] || { echo "FAILED: second run ($out)"; exit 1; }

# Rollback gives the old rows back, and keeps a tag that a later save added.
rollback
want "$snap" "$before" "rollback restores the tags"
want "select count(*) from pg_proc where proname='sync_product_tags'" 0 "rollback drops the function"
[ "$(view_tags 5)" = Jeans,Sale ] || { echo "FAILED: rollback view (got $(view_tags 5))"; exit 1; }
save "$(item 3 S1 Dresses,Later)"; rollback
is 3 Dresses,Later "a second rollback leaves later tags"
migrate >/dev/null
is 1 Pants "repair runs again after a rollback"

# A later repair must not overwrite the backup.
psql_ -c "insert into product_tags select p.id, t.id from products p, tags t where p.item_link='https://x/1' and t.name='Dresses'" >/dev/null
if out=$(migrate); then echo "FAILED: a second backup should be refused"; exit 1; fi
[[ $out == *"backup of an earlier repair"* ]] || { echo "FAILED: refusal ($out)"; exit 1; }
is 1 Dresses,Pants "refused run changes nothing"

# New saves remove tags too.
save "$(item 2 S1 Shirts,Womens tops:Shirts women:Womens)"
is 2 Shirts,Womens "a changed page tag replaces the old one"
# A save part way through a run has one page only: the other page keeps its tag.
save "$(item 2 S1 Blouses tops:Blouses)"
is 2 Blouses,Womens "a partial save keeps the other page"
# A dropped page: the save brings nothing new, and the page becomes old later.
save "$(item 8 S3 Skirts,Swim skirts:Skirts swim:Swim)"
age 8 skirts 8; age 8 swim 20
save "$(item 8 S3 Skirts skirts:Skirts)"; is 8 Skirts,Swim "page 20 days old still counts"
age 8 skirts 8; age 8 swim 45
save "$(item 8 S3 Skirts skirts:Skirts)"; is 8 Skirts "unchanged save removes the tag of a dropped page"
[ "$(view_tags 8)" = Skirts ] || { echo "FAILED: view after drop (got $(view_tags 8))"; exit 1; }
# A product without category pages still takes the payload tags.
save '{"item_link":"https://x/9","store":"S3","item_name":"Item 9","tags":["Belts"]}'
is 9 Belts "payload tags without pages"
echo "REMOVE WRONG PRODUCT TAGS PASSED"
