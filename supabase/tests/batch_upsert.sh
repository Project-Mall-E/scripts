#!/usr/bin/env bash
# Throwaway Postgres 16 in Docker: schemas, then batch upsert gives the same rows as single calls, an
# old schema + migration works, a bad item fails the whole batch, rollback drops the function, grants hold.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
name="batch-sql-$$"
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:16-alpine >/dev/null
until docker exec "$name" pg_isready -U postgres >/dev/null 2>&1; do sleep 1; done
sleep 2
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
want() { [ "$(psql_ -A -c "$1" | tr -d '[:space:]')" = "$2" ] || { echo "FAILED: $3 (got $(psql_ -A -c "$1"))"; exit 1; }; }
psql_ < "$here/stub_supabase.sql"
for f in users stores products; do psql_ < "$sup/schemas/$f.sql" 2>&1 | grep -v NOTICE || true; done
# Same inputs through both paths, in two stores' worth of rows.
A='{"item_link":"https://x/1","store":"S1","item_name":"Red Shirt","tags":["Womens","Tops"],"price":"$10.00","item_image_links":["https://i/1"],"item_descriptions":["soft"]}'
B='{"item_link":"https://x/2","store":"S2","item_name":"Blue Jeans","tags":["Mens"],"price":"$20.00"}'
psql_ -c "select upsert_products_from_json(array['$A'::jsonb,'$B'::jsonb])" >/dev/null
snap="select md5(string_agg(concat_ws('|',p.store,p.item_link,p.item_name,p.price_text,p.price_amount::text,p.item_image_links::text,p.item_descriptions::text,(select string_agg(t.name,',' order by t.name) from product_tags pt join tags t on t.id=pt.tag_id where pt.product_id=p.id)),';' order by p.item_link)) from products p"
batch_md5=$(psql_ -A -c "$snap")
psql_ -c "truncate products, stores, tags cascade" >/dev/null
psql_ -c "select upsert_product_from_json('$A'::jsonb); select upsert_product_from_json('$B'::jsonb)" >/dev/null
single_md5=$(psql_ -A -c "$snap")
[ "$batch_md5" = "$single_md5" ] || { echo "FAILED: batch and single rows differ"; exit 1; }
want "select count(*) from stores" 2 "stores rows"
want "select count(*) from products" 2 "products rows"
# Idempotent: same batch again changes nothing.
psql_ -c "select upsert_products_from_json(array['$A'::jsonb,'$B'::jsonb])" >/dev/null
want "select count(*) from products" 2 "second run no duplicates"
# Empty and null arrays are fine.
psql_ -c "select upsert_products_from_json(array[]::jsonb[]); select upsert_products_from_json(null)" >/dev/null
# One bad item (no item_link) fails the whole batch; nothing from it is saved.
psql_ -c "truncate products, stores, tags cascade" >/dev/null
if psql_ -c "select upsert_products_from_json(array['$A'::jsonb,'{\"store\":\"S\"}'::jsonb])" >/dev/null 2>&1; then echo "FAILED: bad batch should error"; exit 1; fi
want "select count(*) from products" 0 "failed batch rolls back"
# Grants: only service_role.
want "select has_function_privilege('service_role','public.upsert_products_from_json(jsonb[])','execute')" t "service_role may run"
want "select has_function_privilege('authenticated','public.upsert_products_from_json(jsonb[])','execute')" f "authenticated may not"
want "select has_function_privilege('anon','public.upsert_products_from_json(jsonb[])','execute')" f "anon may not"
# Rollback drops it; migration brings it back and is safe twice.
psql_ < "$sup/rollbacks/20261220140000_upsert_products_from_json.down.sql" 2>&1 | grep -v NOTICE || true
want "select count(*) from pg_proc where proname='upsert_products_from_json'" 0 "rollback drops function"
psql_ < "$sup/migrations/20261220140000_upsert_products_from_json.sql"
psql_ < "$sup/migrations/20261220140000_upsert_products_from_json.sql"
want "select count(*) from pg_proc where proname='upsert_products_from_json'" 1 "migration creates function"
want "select has_function_privilege('authenticated','public.upsert_products_from_json(jsonb[])','execute')" f "authenticated may not after migration"
# --- One write per product, and an unchanged product is only marked as seen.
psql_ -c "truncate products, stores, tags cascade" >/dev/null
psql_ -c "create table writes (op text); create function count_write() returns trigger language plpgsql as \$\$ begin insert into writes values (tg_op); return null; end \$\$;
  create trigger trg_count_write after insert or update on products for each row execute function count_write();"
C='{"item_link":"https://x/3","store":"S3","item_name":"Green Coat","style_group_id":"S3:coat","tags":["Womens"],"price":"$30.00","price_amount":30,"categories":[{"url":"https://c/old","tags":["Coats"]},{"url":"https://c/recent","tags":["Sale"]}]}'
save() { psql_ -c "truncate writes; select upsert_products_from_json(array['$1'::jsonb])" >/dev/null; }
writes() { want "select coalesce(string_agg(op,','),'') from writes" "$1" "$2"; }
# Everything a save could change on the product and its related rows, except the "seen" times.
state="select md5(concat_ws('|',(select (to_jsonb(p)-'last_seen_at'-'updated_at')::text from products p where item_link='https://x/3'),
  (select string_agg(xmin::text,',' order by name) from stores), (select string_agg(xmin::text,',' order by name) from tags),
  (select string_agg(xmin::text,',' order by tag_id) from product_tags)))"
age="alter table products disable trigger user;
  update products set last_seen_at = now() - interval '40 days', updated_at = now() - interval '40 days';
  alter table products enable trigger user;
  update product_categories set last_seen = now() - interval '8 days' where category_url='https://c/old';
  update product_categories set last_seen = now() - interval '6 days' where category_url='https://c/recent';"
save "$C"; writes INSERT "new product is one write"
want "select style_group_id from products" S3:coat "style group is stored by the insert"
psql_ -c "$age" >/dev/null
before=$(psql_ -A -c "$state")
save "$C"; writes UPDATE "equal payload is one write"
[ "$(psql_ -A -c "$state")" = "$before" ] || { echo "FAILED: equal payload changed more than the seen times"; exit 1; }
want "select last_seen_at > now() - interval '1 minute' from products" t "equal payload refreshes last_seen_at"
want "select updated_at > now() - interval '1 minute' from products" t "updated_at follows, so the stale delete keeps the row"
want "select last_seen > now() - interval '1 minute' from product_categories where category_url='https://c/old'" t "8 day old category is refreshed"
want "select last_seen < now() - interval '5 days' from product_categories where category_url='https://c/recent'" t "6 day old category is left alone"
# A payload with only some of the stored tags and category pages (saved part way through a run) adds nothing.
part=${C/\[\"Womens\"\]/[]}; part=${part/,\{\"url\":\"https:\/\/c\/recent\",\"tags\":\[\"Sale\"\]\}/}
[ "$part" != "$C" ] && [[ $part != *c/recent* && $part == *'"tags":[]'* ]] || { echo "FAILED: partial fixture"; exit 1; }
psql_ -c "$age" >/dev/null
before=$(psql_ -A -c "$state")
save "$part"; writes UPDATE "partial payload is one write"
[ "$(psql_ -A -c "$state")" = "$before" ] || { echo "FAILED: partial payload changed more than the seen times"; exit 1; }
want "select last_seen > now() - interval '1 minute' from product_categories where category_url='https://c/old'" t "partial payload refreshes its category"
want "select jsonb_array_length(raw->'categories') from products" 2 "raw keeps the fuller list"
# The same category page with other tags, and a new category page, are changes.
for G in "${C/\[\"Sale\"\]/[\"Clearance\"]}" "${C/https:\/\/c\/recent/https:\/\/c\/new}"; do
  [ "$G" != "$C" ] || { echo "FAILED: category fixture"; exit 1; }
  save "$C"; save "$G"; writes UPDATE "changed category is one write"
  want "select raw = '$G'::jsonb from products" t "changed category is stored in full"
done
save "$C"
# Changed data: one write, and the new values are stored.
D=${C/Green Coat/Olive Coat}; D=${D/S3:coat/S3:olive}
save "$D"; writes UPDATE "changed payload is one write"
want "select item_name||'/'||style_group_id from products" "OliveCoat/S3:olive" "changed values stored"
want "select search_doc @@ to_tsquery('english','olive') from products" t "search document follows"
# A payload without a style group keeps the old one.
save "${D/\"style_group_id\":\"S3:olive\",/}"; writes UPDATE "payload without style group"
want "select style_group_id from products" S3:olive "style group kept"
# A new tag makes the payload different. No category page gives it, so it is not kept.
E=${D/\[\"Womens\"\]/[\"Womens\",\"Outerwear\"]}
save "$E"; writes UPDATE "new tag is one write"
want "select string_agg(t.name,',' order by t.name) from product_tags pt join tags t on t.id=pt.tag_id" "Coats,Sale" "the category pages decide the tags"
# Page facts: one write, kept by a later listing-only save.
F=${E%\}}',"pdp_fetched_at":"2026-01-02T03:04:05+00:00","description":"warm wool","brand":"Acme","sku":"K9","color_name":"moss","material":"wool","list_price":45,"sale_price":31,"in_stock":false}'
save "$F"; writes UPDATE "page read is one write"
facts="select concat_ws('|',description,brand,sku,color_name,material,list_price,sale_price,in_stock,pdp_fetched_at is not null) from products"
want "$facts" "warmwool|Acme|K9|moss|wool|45.00|31.00|f|t" "page facts stored"
save "$E"; writes UPDATE "listing-only after page read"
want "$facts" "warmwool|Acme|K9|moss|wool|45.00|31.00|f|t" "page facts kept"
psql_ -c "truncate products cascade" >/dev/null
save "$F"; writes INSERT "new product with page facts is one write"
want "$facts" "warmwool|Acme|K9|moss|wool|45.00|31.00|f|t" "page facts inserted"
psql_ -c "drop trigger trg_count_write on products" >/dev/null
# Rollback puts the old function back (an equal payload is rewritten in full); the migration is safe twice.
m=20261223150000_one_write_per_saved_product
stamp() { psql_ -c "update stores set updated_at = now()" >/dev/null; psql_ -A -c "select xmin from stores where name='S3'"; }
psql_ < "$sup/rollbacks/$m.down.sql"
x=$(stamp); psql_ -c "select upsert_product_from_json('$F'::jsonb)" >/dev/null
[ "$(psql_ -A -c "select xmin from stores where name='S3'")" != "$x" ] || { echo "FAILED: rollback should rewrite on an equal payload"; exit 1; }
psql_ < "$sup/migrations/$m.sql"
psql_ < "$sup/migrations/$m.sql"
x=$(stamp); psql_ -c "select upsert_product_from_json('$F'::jsonb)" >/dev/null
[ "$(psql_ -A -c "select xmin from stores where name='S3'")" = "$x" ] || { echo "FAILED: migration should skip an equal payload"; exit 1; }
want "select has_function_privilege('authenticated','public.upsert_product_from_json(jsonb)','execute')" f "authenticated may not"
want "select has_function_privilege('service_role','public.upsert_product_from_json(jsonb)','execute')" t "service_role may run"
echo "BATCH UPSERT SQL PASSED"
