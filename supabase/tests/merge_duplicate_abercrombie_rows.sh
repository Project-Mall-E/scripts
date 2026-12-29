#!/usr/bin/env bash
# Checks migrations/20261221200000_merge_duplicate_abercrombie_rows.sql and its rollback on a throwaway Postgres 17 in Docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
mig="$sup/migrations/20261221200000_merge_duplicate_abercrombie_rows.sql"
down="$sup/rollbacks/20261221200000_merge_duplicate_abercrombie_rows.down.sql"
name="mergedup-sql-$$"
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:17-alpine >/dev/null
for _ in $(seq 60); do docker exec "$name" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1 && break; sleep 1; done
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
quiet() { psql_ 2>&1 | sed '/NOTICE/d'; }
psql_ < "$here/stub_supabase.sql"
# Like hosted Supabase: the API roles get rights on every new table in public.
psql_ -c "alter default privileges in schema public grant all on tables to anon, authenticated"
for f in users stores products; do quiet < "$sup/schemas/$f.sql"; done
want() { got="$(psql_ -A -c "$1")"; [ "$got" = "$2" ] || { echo "FAILED: $3"; echo "  want: $2"; echo "  got:  $got"; exit 1; }; }

# Ids: 1-3 one colour with no clean row; 4-5 a colour with a clean row; 6 another colour of the same path;
# 7 a clean single row; 8 another store with the same shape of link.
quiet <<'SQL'
insert into products (store, item_name, item_link, price_amount, last_seen_at, created_at, updated_at) values
  ('Abercrombie', 'tee old',    'https://a/p/tee-1?categoryId=1&seq=01&gridProductPosition=3', 10, now() - interval '3 days', now() - interval '9 days', now() - interval '8 days'),
  ('Abercrombie', 'tee newest', 'https://a/p/tee-1?categoryId=2&seq=01',                       11, now() - interval '1 day',  now() - interval '8 days', now() - interval '7 days'),
  ('Abercrombie', 'tee mid',    'https://a/p/tee-1?seq=01&categoryId=3',                       12, now() - interval '2 days', now() - interval '7 days', now() - interval '6 days'),
  ('Abercrombie', 'jean clean', 'https://a/p/jean-2?seq=02',                                   20, now() - interval '5 days', now() - interval '6 days', now() - interval '5 days'),
  ('Abercrombie', 'jean dirty', 'https://a/p/jean-2?categoryId=9&seq=02',                      21, now() - interval '4 days', now() - interval '5 days', now() - interval '4 days'),
  ('Abercrombie', 'tee blue',   'https://a/p/tee-1?categoryId=1&seq=05',                       13, now() - interval '6 days', now() - interval '4 days', now() - interval '3 days'),
  ('Abercrombie', 'hat',        'https://a/p/hat-3?seq=01',                                    30, now() - interval '1 day',  now() - interval '3 days', now() - interval '2 days'),
  ('Other',       'other',      'https://o/p/x?categoryId=1&seq=01',                           40, now() - interval '1 day',  now() - interval '2 days', now() - interval '1 day');
insert into tags (name) values ('t-old'), ('t-new'), ('t-mid'), ('t-both'), ('t-jean'), ('t-jeandirty'), ('t-other');
insert into product_tags (product_id, tag_id)
  select p, (select id from tags where name = n) from (values
    (1, 't-old'), (1, 't-both'), (2, 't-new'), (2, 't-both'), (3, 't-mid'), (4, 't-jean'), (5, 't-jeandirty'), (8, 't-other')) v (p, n);
insert into product_categories (product_id, category_url, site_tags, first_seen, last_seen) values
  (1, 'c/all',  '{men}',       now() - interval '9 days', now() - interval '3 days'),
  (2, 'c/all',  '{tops}',      now() - interval '8 days', now() - interval '1 day'),
  (3, 'c/sale', '{sale}',      now() - interval '7 days', now() - interval '2 days'),
  (4, 'c/jean', '{jeans}',     now() - interval '6 days', now() - interval '5 days'),
  (5, 'c/new',  '{new}',       now() - interval '5 days', now() - interval '4 days'),
  (8, 'c/o',    '{o}',         now() - interval '2 days', now() - interval '1 day');
insert into product_images (product_id, url, view, position) values
  (1, 'img/a', 'old', 1), (1, 'img/b', 'old', 2), (2, 'img/a', 'newest', 1), (3, 'img/c', 'mid', 1), (4, 'img/j', 'clean', 1), (5, 'img/j', 'dirty', 1);
-- Two copies of the tee were tagged (the later row of the two must win); only the dirty jean was.
insert into product_enrichment (product_id, content_hash, tags, search_terms, enrichment_model, enrichment_version, enriched_at) values
  (1, 'h1', '{"category":"tops","colour_family":"red"}', '{crimson}', 'm', 1, now() - interval '3 days'),
  (3, 'h3', '{"category":"tops","colour_family":"green"}', '{olive}', 'm', 1, now() - interval '2 days'),
  (5, 'h5', '{"category":"bottoms"}', '{denim}', 'm', 1, now() - interval '2 days'),
  (8, 'h8', '{}', '{}', 'm', 1, now() - interval '2 days');
SQL

snapshot() {
  for q in "products order by id" "product_tags order by product_id, tag_id" "product_categories order by product_id, category_url" \
    "product_images order by product_id, url" "product_enrichment order by product_id"; do
    echo "== ${q%% *}"; psql_ -A -c "select * from $q"
  done
}
before="$(snapshot)"

dry="$(sed -n '/^-- dry-run:start$/,/^-- dry-run:end$/p' "$mig")"
got="$(psql_ -A -c "$dry" | awk -F'|' '{print $1 ":" $2 ">" $3}' | sort | tr '\n' ' ')"
[ "$got" = "delete:1>2 delete:3>2 delete:5>4 keep:2>2 keep:4>4 keep:6>6 " ] || { echo "FAILED: dry run: $got"; exit 1; }
[ "$(snapshot)" = "$before" ] || { echo "FAILED: the dry run changed data"; exit 1; }

# Above the limit: an error, and nothing changes.
if sed 's/delete_limit constant bigint := 15200/delete_limit constant bigint := 2/' "$mig" | psql_ >/dev/null 2>&1; then
  echo "FAILED: the limit must stop the merge"; exit 1; fi
[ "$(snapshot)" = "$before" ] || { echo "FAILED: a refused merge changed data"; exit 1; }

quiet < "$mig"
want "select string_agg(id::text, ',' order by id) from products" "2,4,6,7,8" "one row per path and seq"
want "select string_agg(item_link, ' ' order by id) from products" "https://a/p/tee-1?seq=01 https://a/p/jean-2?seq=02 https://a/p/tee-1?seq=05 https://a/p/hat-3?seq=01 https://o/p/x?categoryId=1&seq=01" "clean links, other store unchanged"
want "select string_agg(t.name, ',' order by t.name) from product_tags pt join tags t on t.id = tag_id where product_id = 2" "t-both,t-mid,t-new,t-old" "tee tags"
want "select string_agg(t.name, ',' order by t.name) from product_tags pt join tags t on t.id = tag_id where product_id = 4" "t-jean,t-jeandirty" "jean tags"
want "select string_agg(category_url || '=' || array_to_string(site_tags, '+'), ' ' order by category_url) from product_categories where product_id = 2" "c/all=men+tops c/sale=sale" "tee category pages"
want "select first_seen < now() - interval '8 days 12 hours' and last_seen > now() - interval '36 hours' from product_categories where product_id = 2 and category_url = 'c/all'" t "category dates span the copies"
want "select string_agg(url || ':' || view, ' ' order by url) from product_images where product_id = 2" "img/a:newest img/b:old img/c:mid" "tee photos"
want "select view from product_images where product_id = 4" clean "the kept row's photo stays"
want "select string_agg(product_id || ':' || content_hash, ' ' order by product_id) from product_enrichment" "2:h3 4:h5 8:h8" "one LLM tag row"
want "select last_seen_at > now() - interval '36 hours' from products where id = 2" t "tee last seen"
want "select last_seen_at > now() - interval '108 hours' and last_seen_at < now() - interval '3 days' from products where id = 4" t "jean takes the newer last seen"
want "select id from search_catalog('olive')" 2 "search finds the moved LLM tags"
for t in products_merge_backup_map products_merge_backup product_tags_merge_backup product_categories_merge_backup product_images_merge_backup product_enrichment_merge_backup; do
  want "select has_table_privilege('anon', '$t', 'select') or has_table_privilege('authenticated', '$t', 'update')" f "$t closed to API roles"
done
after="$(snapshot)"

quiet < "$mig"
[ "$(snapshot)" = "$after" ] || { echo "FAILED: a second merge changed data"; exit 1; }

quiet < "$down"
restored="$(snapshot)"
[ "$restored" = "$before" ] || { echo "FAILED: rollback differs"; diff <(echo "$before") <(echo "$restored"); exit 1; }
quiet < "$down"
[ "$(snapshot)" = "$before" ] || { echo "FAILED: a second rollback changed data"; exit 1; }
want "select tgenabled from pg_trigger where tgname = 'trg_products_set_updated_at'" O "updated_at trigger is on again"

# Merge again after a rollback, then a scrape sees the tee: rollback keeps the newer data.
quiet < "$mig"
[ "$(psql_ -A -c 'select count(*) from products')" = 5 ] || { echo "FAILED: merge after rollback"; exit 1; }
psql_ -A -c "select upsert_product_from_json('{\"store\":\"Abercrombie\",\"item_name\":\"tee rescraped\",\"item_link\":\"https://a/p/tee-1?seq=01\",\"price_amount\":\"9\",\"tags\":[\"t-later\"],\"categories\":[{\"url\":\"c/sale\",\"tags\":[\"later\"]}]}')" >/dev/null
quiet < "$down"
want "select item_name || ' ' || price_amount || ' ' || item_link from products where id = 2" "tee rescraped 9.00 https://a/p/tee-1?categoryId=2&seq=01" "newer data kept, old link back"
want "select count(*) from products" 8 "all rows back"
# The save took the tags from the category pages (men, tops, later); the rollback adds the old ones back.
want "select string_agg(t.name, ',' order by t.name) from product_tags pt join tags t on t.id = tag_id where product_id = 2" "later,men,t-both,t-new,tops" "later tags kept"
want "select string_agg(category_url || '=' || array_to_string(site_tags, '+'), ' ' order by category_url) from product_categories where product_id = 2" "c/all=tops c/sale=later" "later category kept"
echo "MERGE DUPLICATE ABERCROMBIE ROWS MIGRATION PASSED"
