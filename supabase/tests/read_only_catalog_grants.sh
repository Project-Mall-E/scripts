#!/usr/bin/env bash
# Grants check on a throwaway Postgres 17 in Docker with the default privileges of a Supabase project:
# the declarative schema first, then rollback (the state before), migration (twice) and rollback. Needs docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
file=20261223130000_read_only_catalog_grants
name="grants-sql-$$"
trap 'docker rm -f -v "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:17-alpine >/dev/null
# -h: the server that runs during initdb listens on the socket only.
until docker exec "$name" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do sleep 1; done
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
psql_ < "$here/stub_supabase.sql"
psql_ <<'SQL'
alter role service_role bypassrls;
grant usage on schema public, auth to anon, authenticated, service_role;
alter default privileges for role postgres in schema public grant all on tables to anon, authenticated, service_role;
alter default privileges for role postgres in schema public grant all on sequences to anon, authenticated, service_role;
alter default privileges for role postgres in schema public grant all on functions to anon, authenticated, service_role;
-- Made by the Supabase dashboard on the hosted project, not by this repo.
create function public.rls_auto_enable() returns event_trigger language plpgsql security definer as $$ begin end $$;
SQL
load() { for f in users stores products; do psql_ < "$sup/schemas/$f.sql" 2>&1 | sed '/NOTICE/d'; done; }
run() { psql_ < "$sup/$1" 2>&1 | sed '/NOTICE/d'; }
get() { psql_ -A -c "$1"; }
want() { [ "$(get "$2")" = "$3" ] || { echo "FAILED: $1 (got: $(get "$2"))"; exit 1; }; }

tables="products product_tags product_categories product_images product_enrichment tags search_synonyms products_with_tags"
internal="products_search_vector_from_row(text,text[]) product_search_doc(products) product_search_facets(products)
  products_refresh_search() product_enrichment_refresh_search() set_updated_at() rls_auto_enable() handle_new_user()"
helpers="search_catalog_tsquery(text) catalog_cutoff() catalog_stale_days()
  search_catalog(text,text[],text,text,text[],numeric,numeric,boolean,int,real,bigint,text[],text[],text[],jsonb,text,int)
  search_catalog_facets(text,text[],text,text,text[],numeric,numeric,boolean,text[],text[],text[],jsonb,text)"

# Runs one statement as a role, inside a transaction that is undone. Prints "ok" or "denied".
try() {
  local out
  if out="$(psql_ -c "begin; set local role $1; $2; rollback;" 2>&1)"; then echo ok
  elif grep -qE "permission denied|violates row-level security" <<<"$out"; then echo denied
  else echo "error: $out"; fi
}
expect() { local got; got="$(try "$1" "$2")"; [ "$got" = "$3" ] || { echo "FAILED: $1: $2 (want $3, got $got)"; exit 1; }; }

check_grants() {  # $1 = label
  for t in $tables; do
    want "$1: authenticated has only select on $t" "select string_agg(p, ',') from unnest(array['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER','MAINTAIN']) p where has_table_privilege('authenticated', 'public.$t', p)" "SELECT"
    want "$1: anon has nothing on $t" "select has_table_privilege('anon', 'public.$t', 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')" "f"
    expect authenticated "select * from public.$t limit 1" ok
    expect anon "select * from public.$t limit 1" denied
    [ "$t" = products_with_tags ] && continue  # the view cannot be written to; its rights are checked above
    for role in anon authenticated; do
      col=$(get "select attname from pg_attribute where attrelid = 'public.$t'::regclass and attnum > 0 and attgenerated = '' and attidentity = '' and not attisdropped order by attnum limit 1")
      expect $role "insert into public.$t ($col) select $col from public.$t" denied
      expect $role "update public.$t set $col = $col" denied
      expect $role "delete from public.$t" denied
      expect $role "truncate public.$t cascade" denied
    done
  done
  for f in $internal; do for role in anon authenticated; do
    want "$1: $role may not run $f" "select has_function_privilege('$role', 'public.$f', 'execute')" "f"
  done; done
  for f in $helpers; do
    want "$1: anon may not run $f" "select has_function_privilege('anon', 'public.$f', 'execute')" "f"
    want "$1: authenticated may run $f" "select has_function_privilege('authenticated', 'public.$f', 'execute')" "t"
  done
  for s in products_id_seq tags_id_seq; do for role in anon authenticated; do
    want "$1: $role has nothing on $s" "select has_sequence_privilege('$role', 'public.$s', 'USAGE,SELECT,UPDATE')" "f"
  done; done
  psql_ -c "create table public.new_table (id bigint generated always as identity)"
  for role in anon authenticated; do
    want "$1: a new table gives $role nothing" "select has_table_privilege('$role', 'public.new_table', 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')" "f"
    want "$1: a new sequence gives $role nothing" "select has_sequence_privilege('$role', 'public.new_table_id_seq', 'USAGE,SELECT,UPDATE')" "f"
  done
  want "$1: service_role keeps new tables" "select has_table_privilege('service_role', 'public.new_table', 'INSERT')" "t"
  psql_ -c "drop table public.new_table"
}

# The queries the app sends, as a signed-in user, and the writes of a scrape, as the service role.
check_app_and_scrape() {  # $1 = label
  local product='{"store":"AE","item_name":"Linen Shirt","item_link":"https://x/'"$1"'","price_amount":"30","tags":["linen"],"category_url":"https://x/c","images":[{"url":"https://x/i.jpg"}]}'
  psql_ -c "set role service_role;
    select public.upsert_product_from_json('$product'::jsonb);
    select public.upsert_products_from_json(array['$product'::jsonb]);
    insert into public.product_enrichment (product_id, tags, content_hash, enrichment_model, enrichment_version)
      select id, '{\"colour_family\":\"blue\",\"gender\":\"women\"}', 'h', 'm', 1 from public.products where item_link = 'https://x/$1';
    update public.products set item_name = 'Linen Overshirt' where item_link = 'https://x/$1';
    insert into public.products (store, item_name, item_link) values ('ANF', 'Wool Coat', 'https://x/$1-direct');
    select * from public.hidden_product_counts();" >/dev/null
  want "$1: the scrape saved the product" "select count(*) from products where item_link = 'https://x/$1' and search_doc @@ to_tsquery('english', 'overshirt')" "1"
  local q
  for q in "select * from public.search_catalog('overshirt')" "select * from public.search_catalog('')" \
    "select * from public.search_catalog('pants', stores => array['AE'], only_on_sale => false)" \
    "select * from public.search_catalog('ovreshirt')" "select * from public.search_catalog_facets('shirt')" \
    "select * from public.search_catalog_facets('')" "select * from public.products_with_tags order by created_at desc, id desc limit 40" \
    "select name, domain from public.stores"; do
    expect authenticated "$q" ok
  done
  want "$1: a signed-in user finds the product" "set role authenticated; select count(*) > 0 from public.search_catalog('overshirt')" "t"
}

load
# The rights of signed-out users came later. anon_read_catalog.sh checks them.
run "rollbacks/20261231130000_anon_read_catalog.down.sql"
check_grants "schema"
check_app_and_scrape schema

# Older migrations are checked on the state before the list filters.
run "rollbacks/20261228120000_size_kids_search_filters.down.sql"
helpers="search_catalog_tsquery(text) catalog_cutoff() catalog_stale_days()
  search_catalog(text,text[],text,text,text[],numeric,numeric,boolean,int,real,bigint)
  search_catalog_facets(text,text[],text,text,text[],numeric,numeric,boolean)"
run "rollbacks/$file.down.sql"
want "before: authenticated may truncate products" "select has_table_privilege('authenticated', 'public.products', 'TRUNCATE')" "t"
want "before: anon may truncate tags" "select has_table_privilege('anon', 'public.tags', 'TRUNCATE')" "t"
want "before: anon may not read search_synonyms" "select has_table_privilege('anon', 'public.search_synonyms', 'SELECT')" "f"
want "before: anon may run rls_auto_enable" "select has_function_privilege('anon', 'public.rls_auto_enable()', 'execute')" "t"
run "migrations/$file.sql"
run "migrations/$file.sql"
check_grants "migration"
check_app_and_scrape migration
run "rollbacks/$file.down.sql"
want "rollback gives the rights back" "select has_table_privilege('authenticated', 'public.products', 'TRUNCATE')" "t"
echo "READ ONLY CATALOG GRANTS MIGRATION PASSED"
