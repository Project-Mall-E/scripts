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
echo "BATCH UPSERT SQL PASSED"
