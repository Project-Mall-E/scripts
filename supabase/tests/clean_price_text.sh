#!/usr/bin/env bash
# Checks migrations/20261221190000_clean_price_text.sql and its rollback on a throwaway Postgres 17 in Docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
mig="$sup/migrations/20261221190000_clean_price_text.sql"
down="$sup/rollbacks/20261221190000_clean_price_text.down.sql"
name="pricetext-sql-$$"
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:17-alpine >/dev/null
for _ in $(seq 60); do docker exec "$name" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1 && break; sleep 1; done
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
psql_ < "$here/stub_supabase.sql"
# Like hosted Supabase: the API roles get rights on every new table in public.
psql_ -c "alter default privileges in schema public grant all on tables to anon, authenticated"
for f in users stores products; do psql_ < "$sup/schemas/$f.sql" 2>&1 | sed '/NOTICE/d'; done
want() { got="$(psql_ -A -c "$1")"; [ "$got" = "$2" ] || { echo "FAILED: $3"; echo "  want: $2"; echo "  got:  $got"; exit 1; }; }

psql_ <<'SQL'
insert into products (store, item_name, item_link, price_text, price_amount, original_price_amount, currency) values
  ('A', 'sale',       'l1', 'Was $100, now $70$100$70',             70,    100,   'USD'),
  ('A', 'cents',      'l2', 'Was $98, now $78.40$98$78.40',         78.40, 98,    'USD'),
  ('A', 'pounds',     'l3', 'Was £60, now £45.50£60£45.50',         45.50, 60,    'GBP'),
  ('A', 'no numbers', 'l4', 'Was 55, now 38.5$55$38.50',            null,  null,  null),
  ('C', 'range',      'l5', 'Now:$95.99 — $174.99',                 95.99, null,  'USD'),
  ('C', 'single',     'l6', 'Now:$104.90',                          104.90, null, 'USD'),
  ('X', 'plain',      'l7', '$45',                                  45,    null,  'USD'),
  ('X', 'plain sale', 'l8', '$90.00 $65.00',                        65,    90,    'USD'),
  ('X', 'inside word','l9', 'Snowboard wash $33',                   33,    null,  'USD'),
  ('X', 'no text',    'l10', null,                                  12,    null,  'USD'),
  ('X', 'only words', 'l12', 'Was $41, now $29',                    null,  null,  null);
create table before_copy as select id, price_text, price_amount, original_price_amount, on_sale, updated_at from products;
SQL

texts="select string_agg(coalesce(price_text, 'NULL'), '|' order by id) from products"
old='Was $100, now $70$100$70|Was $98, now $78.40$98$78.40|Was £60, now £45.50£60£45.50|Was 55, now 38.5$55$38.50|Now:$95.99 — $174.99|Now:$104.90|$45|$90.00 $65.00|Snowboard wash $33|NULL|Was $41, now $29'
new='$100 $70|$98 $78.40|£60 £45.50|$55 $38.50|$95.99 — $174.99|$104.90|$45|$90.00 $65.00|Snowboard wash $33|NULL|$41 $29'
amounts="select count(*) from products p join before_copy b using (id) where (p.price_amount, p.original_price_amount, p.on_sale) is distinct from (b.price_amount, b.original_price_amount, b.on_sale)"

psql_ < "$mig" 2>&1 | sed '/NOTICE/d'
want "$texts" "$new" "cleaned text"
want "select count(*) from products where price_text ~* '\y(was|now)\y'" 0 "no was/now left"
want "$amounts" 0 "amounts and on_sale unchanged"
want "select count(*) from products p join before_copy b using (id) where p.item_link in ('l7', 'l8', 'l9', 'l10') and p.updated_at <> b.updated_at" 0 "plain rows not touched"
want "select count(*) from products_price_text_backup" 7 "one backup row per changed product"
want "select has_table_privilege('anon', 'products_price_text_backup', 'select') or has_table_privilege('authenticated', 'products_price_text_backup', 'update')" f "backup closed to API roles"
want "select price_text from search_catalog('cents')" '$98 $78.40' "search returns the clean text"

psql_ < "$mig" 2>&1 | sed '/NOTICE/d'
want "$texts" "$new" "second run changes nothing"

psql_ < "$down"
want "$texts" "$old" "rollback restores the old text"

psql_ < "$mig" 2>&1 | sed '/NOTICE/d'
psql_ -c "update products set price_text = '\$80' where item_link = 'l1'"
psql_ < "$down"
want "select price_text from products where item_link = 'l1'" '$80' "rollback keeps a newer price"
want "select price_text from products where item_link = 'l6'" 'Now:$104.90' "rollback restores the others"

# A shape the cleanup cannot handle stops the migration and changes nothing.
psql_ -c "insert into products (store, item_name, item_link, price_text) values ('X', 'odd', 'l11', 'Was a lot')"
if psql_ < "$mig" >/dev/null 2>&1; then echo "FAILED: leftover row must raise"; exit 1; fi
want "select price_text from products where item_link = 'l6'" 'Now:$104.90' "failed run changes nothing"
echo "CLEAN PRICE TEXT MIGRATION PASSED"
