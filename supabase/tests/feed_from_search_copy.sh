#!/usr/bin/env bash
# The Home feed from the narrow table on a throwaway Postgres 17 in Docker: the same calls give the same rows
# in the same order before and after the migration (run twice) and after the rollback, signed in and signed
# out. After the migration a call does not scan all of products. Needs docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
file=20270101200000_feed_from_search_copy
name="feed-copy-sql-$$"
trap 'docker rm -f -v "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:17-alpine >/dev/null
# -h: the server that runs during initdb listens on the socket only.
until docker exec "$name" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do sleep 1; done
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
apply() { local out; out="$(psql_ -1 < "$sup/$1" 2>&1)" || { echo "FAILED: $1"; echo "$out"; exit 1; }; }
psql_ < "$here/stub_supabase.sql"
for f in users stores products; do apply "schemas/$f.sql"; done
apply "rollbacks/$file.down.sql"

# 600 products in 3 stores: some match the list filters, some have no data, some are too old to show.
psql_ >/dev/null <<'SQL'
insert into public.stores (name) values ('AE'), ('ANF'), ('Alo');
insert into public.products (id, store, item_name, item_link, price_amount, original_price_amount)
  overriding system value
  select g, (array['AE','ANF','Alo'])[1 + (g * 7 + g / 5) % 3], 'Item ' || g, 'https://x/' || g, 10 + g % 90,
    case when g % 4 = 0 then 500 end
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
calls=(
  "1"
  "2, recent_pool => 30"
  "3, recent_pool => 30, gender => 'womens'"
  "4, stores => array['AE','Alo'], category => 'tops', colours => array['black','red'], price_max => 60"
  "5, only_on_sale => true, page_size => 100"
  "6, genders => array['womens'], sizes => $sizes"
  "7, genders => array['womens'], sizes => $sizes, match_mode => 'prefer', page_size => 100, recent_pool => 30"
  "8, genders => array['mens'], match_mode => 'prefer', page_size => 7"
  "9, stores => array['ANF'], page_size => 3"
)
# The first and the second page of each call, all columns, in the order of the call.
answers() {
  local c role
  for role in authenticated anon; do for c in "${calls[@]}"; do
    psql_ -A <<SQL
set role $role;
with p1 as (select row_number() over () o, r.* from public.shuffled_products_by_store($c) r),
cur as (select jsonb_object_agg(store, jsonb_build_object('id', id, 'floor', pool_floor, 'match', match_level)) j
  from (select distinct on (store) * from p1 order by store, o desc) x),
p2 as (select row_number() over () o, r.* from cur, lateral public.shuffled_products_by_store($c, cursors => cur.j) r)
select (select count(*) || ' ' || md5(string_agg(p1::text, '|' order by o)) from p1),
  (select count(*) || ' ' || coalesce(md5(string_agg(p2::text, '|' order by o)), '') from p2);
SQL
  done; done
}
want() { local got; got="$(psql_ -A -c "$2")"; [ "$got" = "$3" ] || { echo "FAILED: $1 (got: $got)"; exit 1; }; }
config="select array_to_string(proconfig, ' ') like '%work_mem=8MB%' from pg_proc where proname = 'shuffled_products_by_store'"
index="select count(*) from pg_indexes where indexname = 'idx_product_search_store'"
anon="select has_function_privilege('anon', oid, 'execute') from pg_proc where proname = 'shuffled_products_by_store'"
# Sequential scans of products in one call of the feed.
scans() {
  psql_ -A <<'SQL'
begin;
set local role anon;
select 1 from public.shuffled_products_by_store(1) limit 0;
select count(*) from public.shuffled_products_by_store(1, page_size => 5) \g /dev/null
reset role;
select seq_scan from pg_stat_xact_user_tables where relname = 'products';
commit;
SQL
}

before="$(answers)"
[ "$(grep -c '^[1-9]' <<<"$before")" = "$((${#calls[@]} * 2))" ] || { echo "FAILED: a call gives no rows: $before"; exit 1; }
want "before: 16 MB" "$config" "f"
psql_ -c "analyze"
[ "$(scans)" -gt 0 ] || { echo "FAILED: before: the test does not see the scan of products"; exit 1; }
apply "migrations/$file.sql"
apply "migrations/$file.sql"
psql_ -c "analyze"
[ "$(answers)" = "$before" ] || { echo "FAILED: the migration changed the feed"; diff <(echo "$before") <(answers); exit 1; }
[ "$(scans)" = 0 ] || { echo "FAILED: the feed scans all of products"; exit 1; }
want "work_mem is 8 MB" "$config" "t"
want "store index" "$index" "1"
want "anon may still call" "$anon" "t"
apply "rollbacks/$file.down.sql"
[ "$(answers)" = "$before" ] || { echo "FAILED: the rollback changed the feed"; exit 1; }
want "rollback: 16 MB" "$config" "f"
want "rollback: no store index" "$index" "0"
want "anon may still call after the rollback" "$anon" "t"
echo "FEED FROM SEARCH COPY MIGRATION PASSED"
