#!/usr/bin/env bash
# Checks migrations/20261222180000_remove_carhartt_badge_images.sql and its rollback on a throwaway Postgres 17 in Docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
mig="$sup/migrations/20261222180000_remove_carhartt_badge_images.sql"
down="$sup/rollbacks/20261222180000_remove_carhartt_badge_images.down.sql"
name="carharttimg-sql-$$"
trap 'docker rm -fv "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:17-alpine >/dev/null
for _ in $(seq 60); do docker exec "$name" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1 && break; sleep 1; done
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
psql_ < "$here/stub_supabase.sql"
# Like hosted Supabase: the API roles get rights on every new table in public.
psql_ -c "alter default privileges in schema public grant all on tables to anon, authenticated"
for f in users stores products; do psql_ < "$sup/schemas/$f.sql" 2>&1 | sed '/NOTICE/d'; done
want() { got="$(psql_ -A -c "$1")"; [ "$got" = "$2" ] || { echo "FAILED: $3"; echo "  want: $2"; echo "  got:  $got"; exit 1; }; }

psql_ <<'SQL'
insert into products (store, item_name, item_link, item_image_link, item_image_links) values
  ('Carhartt', 'one badge', 'l1', 'c/UPF50', array['c/UPF50', 'c/101?$pdp-primary-image-static$']),
  ('Carhartt', 'two badges', 'l2', 'c/ProductBadge_LightRain',
     array['c/ProductBadge_LightRain', 'c/Never_Seen', 'c/102?$pdp-primary-image-static$']),
  ('Carhartt', 'clean', 'l3', 'c/103?$pdp-primary-image-static$', array['c/103?$pdp-primary-image-static$']),
  ('Carhartt', 'no photo', 'l4', 'c/Exclusive', array['c/Exclusive']),
  ('Other', 'other store', 'l5', 'o/badge', array['o/badge', 'o/105?$pdp-primary-image-static$']);
SQL

state="select string_agg(item_image_link || ' ' || array_to_string(item_image_links, ','), '|' order by item_link) from products"
old="$(psql_ -A -c "$state")"
new='c/101?$pdp-primary-image-static$ c/101?$pdp-primary-image-static$|c/102?$pdp-primary-image-static$ c/102?$pdp-primary-image-static$|c/103?$pdp-primary-image-static$ c/103?$pdp-primary-image-static$|c/Exclusive c/Exclusive|o/badge o/badge,o/105?$pdp-primary-image-static$'

psql_ < "$mig" 2>&1 | sed '/NOTICE/d'
want "$state" "$new" "only photos stay on Carhartt rows"
want "select count(*) from products_carhartt_image_backup" 2 "one backup row per changed product"
want "select has_table_privilege('anon', 'products_carhartt_image_backup', 'select') or has_table_privilege('authenticated', 'products_carhartt_image_backup', 'update')" f "backup closed to API roles"

psql_ < "$mig" 2>&1 | sed '/NOTICE/d'
want "$state" "$new" "second run changes nothing"
psql_ < "$down"
want "$state" "$old" "rollback restores the old links"

psql_ < "$mig" 2>&1 | sed '/NOTICE/d'
psql_ -c "update products set item_image_link = 'c/new', item_image_links = array['c/new'] where item_link = 'l1'"
psql_ < "$down"
want "select item_image_link from products where item_link = 'l1'" 'c/new' "rollback keeps newer images"
want "select item_image_link from products where item_link = 'l2'" 'c/ProductBadge_LightRain' "rollback restores the others"
echo "CARHARTT BADGE IMAGES MIGRATION PASSED"
