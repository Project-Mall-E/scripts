#!/usr/bin/env bash
# The narrow search table on a throwaway Postgres 17 in Docker: the same searches and filter counts give the
# same rows in the same order before and after the migration (run twice) and after the rollback, for a
# signed-out user. Also: the copy follows every insert, update and delete of products. Needs docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
file=20270101160000_search_narrow_table
name="narrow-sql-$$"
trap 'docker rm -f -v "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:17-alpine >/dev/null
# -h: the server that runs during initdb listens on the socket only.
until docker exec "$name" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do sleep 1; done
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
apply() { local out; out="$(psql_ -1 < "$sup/$1" 2>&1)" || { echo "FAILED: $1"; echo "$out"; exit 1; }; }
want() { local got; got="$(psql_ -A -c "$2")"; [ "$got" = "$3" ] || { echo "FAILED: $1 (got: $got)"; exit 1; }; }
psql_ < "$here/stub_supabase.sql"
# As on Supabase. The default rights on a new table must be taken back by the migration.
psql_ -c "alter role service_role bypassrls"
psql_ -c "alter default privileges for role postgres in schema public grant all on tables to anon, authenticated, service_role"
for f in users stores products; do apply "schemas/$f.sql"; done
apply "rollbacks/$file.down.sql"

# 600 products in 3 stores, with different names, prices and facets. Some are too old to show.
psql_ >/dev/null <<'SQL'
insert into public.stores (name) values ('AE'), ('ANF'), ('Alo');
insert into public.products (store, item_name, item_link, price_amount, original_price_amount, item_descriptions)
  select (array['AE','ANF','Alo'])[1 + (g * 7 + g / 5) % 3],
    (array['Linen Shirt','Denim Jeans','Black Dress','Shirt Dress'])[1 + g % 4] || ' ' || g, 'https://x/' || g,
    10 + g % 90, case when g % 5 = 0 then 500 end, array[repeat('soft shirt cotton ', g % 3)]
  from generate_series(1, 600) g;
update public.products set facets = array_remove(array[
    (array['gender:womens','gender:mens',null])[1 + id % 3],
    (array['category:tops','category:shoes'])[1 + id % 2],
    (array['colour:black','colour:red','colour:blue',null])[1 + id % 4],
    case when id % 5 = 0 then 'size:letter:m' when id % 5 = 1 then 'size:letter:l' end,
    case when id % 5 < 2 then 'size:known:letter' end], null);
update public.products set last_seen_at = now() - interval '40 days' where id % 29 = 0;
SQL

sizes="'[{\"section\":\"womens\",\"sizes\":[\"letter:m\"]}]'"
searches=(
  "''" "'shirt'" "'jeans'" "'black dress'" "'linnen'" "'shirt -dress'"
  "'shirt', stores => array['AE','Alo'], category => 'tops', colours => array['black','red'], price_max => 60"
  "'dress', only_on_sale => true, page_size => 100"
  "'shirt', gender => 'womens', price_min => 20"
  "'shirt', genders => array['womens'], sizes => $sizes, match_mode => 'prefer', page_size => 100"
)
# The first and the second page of each search (all columns, in order), then its filter counts.
answers() {
  local c
  for c in "${searches[@]}"; do
    psql_ -A <<SQL
set role anon;
with p1 as (select row_number() over () o, r.* from public.search_catalog($c) r),
last as (select * from p1 order by o desc limit 1),
p2 as (select row_number() over () o, r.* from last, lateral public.search_catalog($c,
  cursor_rank => last.rank, cursor_id => last.id, cursor_match => last.match_level) r)
select (select count(*) || ' ' || coalesce(md5(string_agg(p1::text, '|' order by o)), '') from p1),
  (select count(*) || ' ' || coalesce(md5(string_agg(p2::text, '|' order by o)), '') from p2);
SQL
    # The facet function has no page arguments.
    local f="${c/, page_size => 100/}"
    psql_ -A -c "set role anon; select count(*) || ' ' || coalesce(md5(string_agg(r::text, '|' order by o)), '') from (select row_number() over () o, x as r from public.search_catalog_facets($f) x) y"
  done
}
reads_copy="select count(*) from pg_proc where proname in ('search_catalog','search_catalog_facets') and prosrc like '%public.product_search %'"
anon="select bool_and(has_function_privilege('anon', oid, 'execute')) from pg_proc where proname in ('search_catalog','search_catalog_facets')"

before="$(answers)"
[ "$(grep -c '^[1-9]' <<<"$before")" -eq $((${#searches[@]} * 2)) ] || { echo "FAILED: a search gives no rows: $before"; exit 1; }
want "before: the functions read products" "$reads_copy" "0"
apply "migrations/$file.sql"
apply "migrations/$file.sql"
[ "$(answers)" = "$before" ] || { echo "FAILED: the migration changed a result"; diff <(echo "$before") <(answers); exit 1; }
want "the functions read the copy" "$reads_copy" "2"
want "anon may still call" "$anon" "t"
want "anon may only read the copy" "select has_table_privilege('anon','public.product_search','select')::text || has_table_privilege('anon','public.product_search','insert,update,delete')::text || has_table_privilege('authenticated','public.product_search','insert,update,delete')::text" "truefalsefalse"

# The copy follows products: the scraper's writes, the enrichment trigger and a delete.
differs="select count(*) from public.products p full join public.product_search s using (id)
  where (s.store, s.item_name, s.price_amount, s.on_sale, s.last_seen_at, s.facets, s.search_doc)
  is distinct from (p.store, p.item_name, p.price_amount, p.on_sale, p.last_seen_at, p.facets, p.search_doc)"
want "after the backfill" "$differs" "0"
psql_ >/dev/null <<'SQL'
set role service_role;
select public.upsert_product_from_json('{"store":"AE","item_name":"Wool Coat","item_link":"https://x/new","price_amount":"70","tags":["Womens"]}');
select public.upsert_product_from_json('{"store":"AE","item_name":"Wool Parka","item_link":"https://x/new","price_amount":"55","original_price":"80","tags":["Mens"]}');
update public.products set last_seen_at = now() - interval '1 day' where id = 2;
insert into public.product_enrichment (product_id, tags, content_hash, enrichment_model, enrichment_version)
  values (3, '{"category":"bags","colour_family":"green"}', 'h', 'm', 1);
delete from public.products where id = 4;
reset role;
SQL
want "after writes" "$differs" "0"
want "a new product is found" "set role anon; select item_name from public.search_catalog('parka')" "Wool Parka"
want "enrichment is found" "set role anon; select id from public.search_catalog('green bags')" "3"

apply "rollbacks/$file.down.sql"
want "rollback: the functions read products" "$reads_copy" "0"
want "rollback: no copy" "select to_regclass('public.product_search') is null" "t"
want "anon may still call after the rollback" "$anon" "t"
apply "migrations/$file.sql"
want "migrate again" "$differs" "0"
echo "SEARCH NARROW TABLE MIGRATION PASSED"
