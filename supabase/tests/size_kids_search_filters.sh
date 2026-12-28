#!/usr/bin/env bash
# Round trip on a throwaway Postgres 17 in Docker (the hosted major version): schemas, rollback to the state
# before, data, the old calls, migration (twice), checks, rollback. Needs docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
m=20261228120000_size_kids_search_filters
name="size-search-sql-$$"
trap 'docker rm -f -v "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:17-alpine >/dev/null
until docker exec "$name" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do sleep 1; done
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
psql_ < "$here/stub_supabase.sql"
for f in users stores products; do psql_ < "$sup/schemas/$f.sql" 2>&1 | grep -v NOTICE || true; done
# A failed migration or rollback must fail the test.
apply() { local out; out="$(psql_ -1 < "$1" 2>&1)" || { echo "FAILED: $1"; echo "$out"; exit 1; }; }
migrate() { apply "$sup/migrations/$m.sql"; }
rollback() { apply "$sup/rollbacks/$m.down.sql"; }
rollback

psql_ <<'DATA' >/dev/null
insert into public.stores (name) values ('S'), ('T');
insert into public.tags (name) values ('Womens'), ('Mens'), ('Kids'), ('Unisex'), ('Girls'), ('Boys');
-- One product for each case: distinct names, stores, prices and sizes.
create temp table fixture (id bigint, store text, name text, tags text[], ranges text[], sizes text);
insert into fixture values
  (1, 'S', 'M top',        '{Womens}', '{}', '[["M","letter","M",true],["L","letter","L",false]]'),
  (2, 'S', 'curve dress',  '{Womens}', '{plus}', '[["16","numeric","16",true]]'),
  (3, 'S', 'plain top',    '{Womens}', '{}', '[]'),
  (4, 'S', 'bag',          '{Womens}', '{}', '[["OS","one-size","one-size",true]]'),
  (5, 'S', 'mens tee',     '{Mens}',   '{}', '[["M","letter","M",true]]'),
  (6, 'T', 'boys tee',     '{Kids,Boys}', '{}', '[["8","kids","8",true]]'),
  (7, 'T', 'girls tee',    '{Kids,Girls}', '{}', '[["8","kids","8",true]]'),
  (8, 'T', 'kids tee',     '{Kids}',   '{}', '[["8","kids","8",true],["?",null,null,true]]'),
  (9, 'S', 'gift card',    '{}',       '{}', '[]'),
  (10, 'T', 'sold out top', '{Womens}', '{}', '[["M","letter","M",false]]'),
  (11, 'S', 'sneaker',     '{Womens}', '{}', '[["8","shoe-women","8",true]]'),
  (12, 'T', 'petite top',  '{Womens}', '{petite}', '[["M","letter","M",null]]'),
  (13, 'T', 'unisex hoodie', '{Unisex}', '{}', '[["L","letter","L",true]]');
insert into public.products (id, store, item_name, item_link, price_amount) overriding system value
  select id, store, 'item ' || name, 'https://x/' || id, 10 + id from fixture;
insert into public.product_tags (product_id, tag_id)
  select f.id, t.id from fixture f join public.tags t on t.name = any (f.tags);
update public.products p set size_ranges = f.ranges::text[], sizes = coalesce((
    select jsonb_agg(jsonb_build_object('label', s ->> 0, 'system', s -> 1, 'value', s -> 2, 'in_stock', s -> 3))
    from jsonb_array_elements(f.sizes::jsonb) s), '[]'::jsonb)
  from fixture f where f.id = p.id;
-- The old facets function does not read sizes: write its values again, as on a database before the migration.
update public.products p set facets = public.product_search_facets(p);

create table public.old_calls (sql text, result text);
insert into public.old_calls (sql)
select format('select string_agg(%s, '','') from public.%s', c.cols, c.call) from (values
  ('id::text || '':'' || rank::text', 'search_catalog('''')'),
  ('id::text || '':'' || rank::text', 'search_catalog(''item'', gender => ''womens'')'),
  ('id::text', 'search_catalog('''', gender => ''kids'', stores => array[''T''], page_size => 2, cursor_rank => 0, cursor_id => 8)'),
  ('id::text', 'search_catalog(q => ''item'', stores => array[''S''], price_min => 12, price_max => 19, only_on_sale => false)'),
  ('facet || value || n::text', 'search_catalog_facets('''') where facet in (''store'', ''gender'', ''category'', ''colour'', ''on_sale'')'),
  ('facet || value || n::text', 'search_catalog_facets(q => ''item'', gender => ''womens'', stores => array[''S'']) where facet in (''store'', ''gender'', ''category'', ''colour'', ''on_sale'')'),
  ('id::text || '':'' || pool_floor::text', 'shuffled_products_by_store(5)'),
  ('id::text', 'shuffled_products_by_store(5, gender => ''womens'', recent_pool => 2, page_size => 3, cursors => ''{"S":{"id":2,"floor":4}}'')'),
  ('id::text', 'newest_products_by_store(gender => ''womens'')')
) c (cols, call);
do $$
declare r record; v text;
begin
  for r in select ctid, sql from public.old_calls loop
    execute r.sql into v;
    update public.old_calls set result = v where ctid = r.ctid;
  end loop;
end $$;
DATA

before="$(psql_ -A -c 'select id, updated_at, facets from products order by id')"
migrate
migrate
psql_ < "$here/size_kids_search_filters.sql" 2>&1 | grep -v NOTICE >/dev/null || { psql_ < "$here/size_kids_search_filters.sql"; exit 1; }
[ "$(psql_ -A -c 'select id, updated_at from products order by id')" = "$(cut -d'|' -f1,2 <<<"$before")" ] || { echo "FAILED: the backfill moved updated_at"; exit 1; }

rollback
[ "$(psql_ -A -c 'select id, updated_at, facets from products order by id')" = "$before" ] || { echo "FAILED: rollback gives other facets"; exit 1; }
[ "$(psql_ -A -c "select count(*) from pg_proc where proname like 'catalog\_%\_level' or proname = 'catalog_filter'")" = 0 ] || { echo "FAILED: rollback keeps helpers"; exit 1; }
psql_ <<'CHECK' >/dev/null
do $$
declare r record; v text;
begin
  for r in select * from public.old_calls loop
    execute r.sql into v;
    if v is distinct from r.result then raise exception 'FAILED after rollback: %', r.sql; end if;
  end loop;
end $$;
CHECK
migrate
echo "SIZE AND KIDS SEARCH FILTERS PASSED"
