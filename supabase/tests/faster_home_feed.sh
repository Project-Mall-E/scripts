#!/usr/bin/env bash
# The faster Home feed on a throwaway Postgres 17 in Docker: the same calls give the same rows in the same
# order before and after the migration (run twice) and after the rollback. Needs docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
file=20270101120000_faster_home_feed
name="feed-sql-$$"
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
)
# The first and the second page of each call, all columns, in the order of the call.
answers() {
  local c
  for c in "${calls[@]}"; do
    psql_ -A <<SQL
set role authenticated;
with p1 as (select row_number() over () o, r.* from public.shuffled_products_by_store($c) r),
cur as (select jsonb_object_agg(store, jsonb_build_object('id', id, 'floor', pool_floor, 'match', match_level)) j
  from (select distinct on (store) * from p1 order by store, o desc) x),
p2 as (select row_number() over () o, r.* from cur, lateral public.shuffled_products_by_store($c, cursors => cur.j) r)
select (select count(*) || ' ' || md5(string_agg(p1::text, '|' order by o)) from p1),
  (select count(*) || ' ' || coalesce(md5(string_agg(p2::text, '|' order by o)), '') from p2);
SQL
  done
}
want() { local got; got="$(psql_ -A -c "$2")"; [ "$got" = "$3" ] || { echo "FAILED: $1 (got: $got)"; exit 1; }; }
config="select array_to_string(proconfig, ' ') like '%work_mem=16MB%' from pg_proc where proname = 'shuffled_products_by_store'"
vacuum="select coalesce(array_to_string(reloptions, ' '), '') from pg_class where oid = 'public.products'::regclass"
anon="select has_function_privilege('anon', oid, 'execute') from pg_proc where proname = 'shuffled_products_by_store'"

before="$(answers)"
[ "$(grep -c '^[1-9]' <<<"$before")" = "${#calls[@]}" ] || { echo "FAILED: a call gives no rows: $before"; exit 1; }
want "before: no work_mem" "$config" "f"
apply "migrations/$file.sql"
apply "migrations/$file.sql"
[ "$(answers)" = "$before" ] || { echo "FAILED: the migration changed the feed"; exit 1; }
want "work_mem is set" "$config" "t"
want "products is vacuumed more often" "$vacuum" "autovacuum_vacuum_scale_factor=0.05"
want "anon may still call" "$anon" "t"
apply "rollbacks/$file.down.sql"
[ "$(answers)" = "$before" ] || { echo "FAILED: the rollback changed the feed"; exit 1; }
want "rollback: no work_mem" "$config" "f"
want "rollback: default autovacuum" "$vacuum" ""
want "anon may still call after the rollback" "$anon" "t"
echo "FASTER HOME FEED MIGRATION PASSED"
