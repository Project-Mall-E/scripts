-- Checks for shuffled_products_by_store. Run on a database that has the schemas and migrations applied
-- (see supabase/tests/shuffled_products_by_store.sh). Everything is rolled back. A failed check raises an exception.
begin;

create function pg_temp.check_that(ok boolean, what text) returns void language plpgsql as $$
begin
  if not coalesce(ok, false) then raise exception 'FAILED: %', what; end if;
end $$;

insert into public.stores (name) values ('AE'), ('ANF'), ('Alo'), ('Empty');
insert into public.products (id, store, item_name, item_link, price_amount, original_price_amount)
overriding system value
select g, (array['AE','ANF','Alo'])[1 + (g * 7 + g / 5) % 3], 'Item ' || g, 'https://x/' || g, 10 + g,
  case when g % 4 = 0 then 500 end
from generate_series(1, 300) g;
insert into public.product_enrichment (product_id, content_hash, tags, search_terms, enrichment_model, enrichment_version)
select g, 'h', jsonb_build_object(
    'gender', (array['mens','womens'])[1 + g % 2],
    'category', (array['tops','bottoms','dresses'])[1 + g % 3],
    'colour_family', (array['red','blue','green','black','white'])[1 + g % 5]), array[]::text[], 'm', 1
from generate_series(1, 300) g where g % 11 <> 0;
insert into public.tags (id, name) overriding system value values (1, 'winter'), (2, 'cotton');
insert into public.product_tags (product_id, tag_id) select g, t from generate_series(1, 300) g, (values (1), (2)) x(t) where g % 6 = 0;
update public.products set color_name = 'Store Plum' where id % 13 = 0;
-- Rows too old to show.
update public.products set last_seen_at = now() - interval '31 days' where id in (3, 50, 290);

-- Every page of every store, in the order the calls return them.
create function pg_temp.page_all(seed bigint, size int, pool int default null, gender text default null,
  category text default null, colours text[] default null, price_min numeric default null,
  price_max numeric default null, only_on_sale boolean default null) returns table (store text, ids bigint[])
language plpgsql as $$
declare wanted text[] := array['AE','ANF','Alo','Empty']; cur jsonb := '{}'; page record; calls int := 0;
  seen jsonb := '{}';
begin
  while cardinality(wanted) > 0 loop
    calls := calls + 1;
    if calls > 500 then raise exception 'FAILED: paging does not end'; end if;
    for page in
      select w.s as name, array_agg(r.id order by r.n) filter (where r.id is not null) as ids,
        (array_agg(r.id order by r.n desc))[1] as last, max(r.pool_floor) as floor
      from unnest(wanted) w(s)
      left join public.shuffled_products_by_store(seed, wanted, gender, category, colours, price_min, price_max,
        only_on_sale, size, cur, pool) with ordinality r(id, store, item_name, item_image_link, item_image_links,
        item_link, price_text, price, original_price, on_sale, item_descriptions, tags, style_group_id, color_name,
        rank, pool_floor, n) on r.store = w.s
      group by w.s
    loop
      if page.ids is null then
        wanted := array_remove(wanted, page.name);
      else
        seen := jsonb_set(seen, array[page.name], coalesce(seen -> page.name, '[]') || to_jsonb(page.ids));
        cur := cur || jsonb_build_object(page.name, jsonb_build_object('id', page.last, 'floor', page.floor));
      end if;
    end loop;
  end loop;
  return query select e.key, array(select x::bigint from jsonb_array_elements_text(e.value) with ordinality a(x, o) order by o)
    from jsonb_each(seen) e;
end $$;

create function pg_temp.sorted(a bigint[]) returns bigint[] language sql as $$ select array(select x from unnest(a) x order by x) $$;

-- Paging to the end returns each matching product once: the same set that newest_products_by_store has.
create function pg_temp.same_set(what text, gender text default null, category text default null,
  colours text[] default null, price_min numeric default null, price_max numeric default null,
  only_on_sale boolean default null, pool int default null) returns void language plpgsql as $$
declare s text; got bigint[]; want bigint[]; total int := 0;
begin
  foreach s in array array['AE','ANF','Alo','Empty'] loop
    select coalesce(pg_temp.sorted(a.ids), '{}') into got
    from pg_temp.page_all(5, 7, pool, gender, category, colours, price_min, price_max, only_on_sale) a where a.store = s;
    got := coalesce(got, '{}');
    select coalesce(array_agg(x.id order by x.id), '{}') into want
    from public.newest_products_by_store(array[s], gender, category, colours, price_min, price_max, only_on_sale, 100) x;
    perform pg_temp.check_that(cardinality(want) < 100, what || ': the reference list is cut off');
    perform pg_temp.check_that(got = want, what || ': ' || s || ' has repeated, missing or extra products');
    total := total + cardinality(want);
  end loop;
  perform pg_temp.check_that(total > 0, what || ': the filter matches no rows, so it tests nothing');
end $$;

-- Without a filter a store has about 100 rows, more than the reference list holds, so compare with the table.
do $$
declare got bigint[]; want bigint[];
begin
  select pg_temp.sorted(array_agg(x)) into got from pg_temp.page_all(5, 7) a, unnest(a.ids) x;
  select array_agg(id order by id) into want from public.products where last_seen_at >= public.catalog_cutoff();
  perform pg_temp.check_that(got = want, 'no filter: each product once');
  select pg_temp.sorted(array_agg(x)) into got from pg_temp.page_all(5, 7, 20) a, unnest(a.ids) x;
  perform pg_temp.check_that(got = want, 'recent pool: each product once, older ones too');
  perform pg_temp.same_set('gender', gender => 'mens');
  perform pg_temp.same_set('category', category => 'dresses');
  perform pg_temp.same_set('colours', colours => array['red','blue']);
  perform pg_temp.same_set('price min', price_min => 250);
  perform pg_temp.same_set('price max', price_max => 90);
  perform pg_temp.same_set('on sale', only_on_sale => true);
  perform pg_temp.same_set('on sale with pool', only_on_sale => true, pool => 6);
  perform pg_temp.same_set('all filters', 'womens', 'tops', array['red','blue','green','black','white'], 15, 250, false);
end $$;

-- Same seed, same order. Another seed, another first page. The order is not by id.
do $$
declare a bigint[]; b bigint[];
begin
  select array_agg(id) into a from public.shuffled_products_by_store(1, array['AE']);
  select array_agg(id) into b from public.shuffled_products_by_store(1, array['AE']);
  perform pg_temp.check_that(a = b, 'the same seed gives the same page');
  select array_agg(id) into b from public.shuffled_products_by_store(2, array['AE']);
  perform pg_temp.check_that(a <> b, 'another seed gives another page');
  perform pg_temp.check_that((select count(*) from unnest(a) x where x = any(b)) <= 12, 'the two pages are mostly different');
  perform pg_temp.check_that(a <> array(select x from unnest(a) x order by x desc), 'the page is not newest first');
end $$;

-- The recent pool: the first pages hold only the newest rows of each store, chosen by the seed.
do $$
declare pool bigint[]; a bigint[]; b bigint[];
begin
  select array_agg(id) into pool from public.newest_products_by_store(array['ANF'], page_size => 30);
  select array_agg(id) into a from public.shuffled_products_by_store(1, array['ANF'], page_size => 10, recent_pool => 30);
  select array_agg(id) into b from public.shuffled_products_by_store(2, array['ANF'], page_size => 10, recent_pool => 30);
  perform pg_temp.check_that(a <@ pool and b <@ pool, 'only the recent pool');
  perform pg_temp.check_that(a <> b, 'the pool is not always the newest rows');
  perform pg_temp.check_that((select bool_and(pg_temp.sorted(p.ids[1:30]) = pg_temp.sorted(pool))
    from pg_temp.page_all(3, 7, 30) p where p.store = 'ANF'), 'the whole pool comes before older rows');
  perform pg_temp.check_that((select min(pool_floor) from public.shuffled_products_by_store(1, array['ANF'], recent_pool => 30))
    = (select min(x) from unnest(pool) x), 'pool_floor is the lowest id of the pool');
end $$;

-- A scrape during paging does not repeat a product or lose an older one.
do $$
declare first_ids bigint[]; rest bigint[] := '{}'; page bigint[]; cur jsonb; want bigint[];
begin
  select array_agg(id order by id) into want from public.products where store = 'ANF' and last_seen_at >= public.catalog_cutoff();
  select array_agg(id), jsonb_build_object('ANF', jsonb_build_object('id', (array_agg(id))[10], 'floor', max(pool_floor)))
    into first_ids, cur from public.shuffled_products_by_store(9, array['ANF'], page_size => 10, recent_pool => 30);
  insert into public.products (id, store, item_name, item_link) overriding system value
  select g, 'ANF', 'New ' || g, 'https://x/' || g from generate_series(301, 340) g;
  loop
    select array_agg(id), jsonb_build_object('ANF', jsonb_build_object('id', (array_agg(id))[count(*)], 'floor', max(pool_floor)))
      into page, cur from public.shuffled_products_by_store(9, array['ANF'], page_size => 10, cursors => cur, recent_pool => 30);
    exit when page is null;
    rest := rest || page;
  end loop;
  perform pg_temp.check_that(cardinality(rest) = (select count(distinct x) from unnest(rest) x) and not first_ids && rest,
    'no product twice after a scrape');
  perform pg_temp.check_that(want <@ (first_ids || rest), 'no earlier product is lost after a scrape');
  delete from public.products where id > 300;
end $$;

-- Stores and page size, as for newest_products_by_store.
do $$
begin
  perform pg_temp.check_that((select jsonb_object_agg(store, n) from (select store, count(*) n from public.shuffled_products_by_store(1) group by store) c)
    = '{"AE":20,"ANF":20,"Alo":20}', 'default is 20 rows per store, and the empty store has none');
  perform pg_temp.check_that((select count(*) from public.shuffled_products_by_store(1, array['Alo'], page_size => 100, price_max => 40))
    = (select count(*) from public.products where store = 'Alo' and price_amount <= 40 and last_seen_at >= public.catalog_cutoff()),
    'a store with fewer rows than a page shows all of them');
  perform pg_temp.check_that((select count(*) from public.shuffled_products_by_store(1, page_size => 0)) = 3, 'page size is at least 1');
  perform pg_temp.check_that((select count(*) from public.shuffled_products_by_store(1, page_size => 1000)) <= 300, 'page size is at most 100');
  perform pg_temp.check_that((select count(*) from public.shuffled_products_by_store(1, array['Alo','Alo'], page_size => 2)) = 2, 'a repeated store is read once');
  perform pg_temp.check_that((select count(*) from public.shuffled_products_by_store(1, '{}')) = 0, 'an empty store list gives nothing');
  perform pg_temp.check_that((select count(*) from public.shuffled_products_by_store(1, array_fill('none'::text, array[50]) || 'AE'::text)) = 0, 'store 51 is ignored');
end $$;

set local role authenticated;
do $$
begin
  perform pg_temp.check_that((select count(*) from public.shuffled_products_by_store(1, page_size => 2)) = 6, 'works as authenticated');
end $$;
reset role;

do $$
declare f constant text := 'public.shuffled_products_by_store(bigint,text[],text,text,text[],numeric,numeric,boolean,int,jsonb,int)';
begin
  perform pg_temp.check_that(has_function_privilege('authenticated', f, 'execute'), 'authenticated may call');
  perform pg_temp.check_that(not has_function_privilege('anon', f, 'execute'), 'anon may not call');
  perform pg_temp.check_that(not has_function_privilege('service_role', f, 'execute'), 'service_role may not call');
end $$;

select 'ALL SHUFFLED PRODUCTS CHECKS PASSED';
rollback;
