-- Checks for newest_products_by_store. Run on a database that has the schemas and migrations applied
-- (see supabase/tests/newest_products_by_store.sh). Everything is rolled back. A failed check raises an exception.
begin;

create function pg_temp.check_that(ok boolean, what text) returns void language plpgsql as $$
begin
  if not coalesce(ok, false) then raise exception 'FAILED: %', what; end if;
end $$;

insert into public.stores (name) values ('AE'), ('ANF'), ('Alo'), ('Empty');
-- Ids of the stores are mixed. Every third row differs in gender, category, colour, price and sale.
insert into public.products (id, store, item_name, item_link, price_amount, original_price_amount)
overriding system value
select g, (array['AE','ANF','Alo'])[1 + (g * 7 + g / 5) % 3], 'Item ' || g, 'https://x/' || g, 10 + g,
  case when g % 4 = 0 then 500 end
from generate_series(1, 90) g;
insert into public.product_enrichment (product_id, content_hash, tags, search_terms, enrichment_model, enrichment_version)
select g, 'h', jsonb_build_object(
    'gender', (array['mens','womens'])[1 + g % 2],
    'category', (array['tops','bottoms','dresses'])[1 + g % 3],
    'colour_family', (array['red','blue','green','black','white'])[1 + g % 5]), array[]::text[], 'm', 1
from generate_series(1, 90) g where g % 11 <> 0;
insert into public.tags (id, name) overriding system value values (1, 'winter'), (2, 'cotton');
insert into public.product_tags (product_id, tag_id) select g, t from generate_series(1, 90) g, (values (1), (2)) x(t) where g % 6 = 0;
update public.products set color_name = 'Store Plum' where id % 13 = 0;
-- Rows too old to show, among them the newest row of the table.
update public.products set last_seen_at = now() - interval '31 days' where id in (3, 50, 90);

-- For each store, the whole rows and their order equal search_catalog with an empty text, for every filter.
create function pg_temp.same_as_search(what text, gender text default null, category text default null,
  colours text[] default null, price_min numeric default null, price_max numeric default null,
  only_on_sale boolean default null, per_store int default 7) returns void language plpgsql as $$
declare s text; got jsonb[]; want jsonb[]; total int := 0;
begin
  foreach s in array array['AE','ANF','Alo','Empty'] loop
    -- Every column of every row, in order. The position column is used to order and then removed.
    select coalesce(array_agg(to_jsonb(x) - 'ordinality' order by x.ordinality), '{}') into got
    from public.newest_products_by_store(null, gender, category, colours, price_min, price_max, only_on_sale,
      per_store) with ordinality x where x.store = s;
    select coalesce(array_agg(to_jsonb(x) - 'ordinality' order by x.ordinality), '{}') into want
    from public.search_catalog('', array[s], gender, category, colours, price_min, price_max, only_on_sale,
      per_store) with ordinality x;
    perform pg_temp.check_that(got = want, what || ': ' || s || ' differs from search_catalog');
    total := total + cardinality(want);
  end loop;
  perform pg_temp.check_that(total > 0, what || ': the filter matches no rows, so it tests nothing');
end $$;

do $$
begin
  perform pg_temp.same_as_search('no filter');
  perform pg_temp.same_as_search('gender', gender => 'mens');
  perform pg_temp.same_as_search('category', category => 'dresses');
  perform pg_temp.same_as_search('colours', colours => array['red','blue']);
  perform pg_temp.same_as_search('empty colour list', colours => '{}');
  perform pg_temp.same_as_search('price min', price_min => 60);
  perform pg_temp.same_as_search('price max', price_max => 40);
  perform pg_temp.same_as_search('on sale', only_on_sale => true);
  perform pg_temp.same_as_search('all filters', 'womens', 'tops', array['red','blue','green','black','white'], 15, 95, false);
  perform pg_temp.same_as_search('large page', per_store => 100);
end $$;

-- The caller sets the rows per store, and chooses the stores.
do $$
begin
  perform pg_temp.check_that((select jsonb_object_agg(store, n) from (select store, count(*) n from public.newest_products_by_store(page_size => 4) group by store) c)
    = '{"AE":4,"ANF":4,"Alo":4}', 'four rows for each store that has products');
  -- Alo has 18 products to show, fewer than the default.
  perform pg_temp.check_that((select jsonb_object_agg(store, n) from (select store, count(*) n from public.newest_products_by_store() group by store) c)
    = '{"AE":20,"ANF":20,"Alo":18}', 'default is 20 rows per store');
  perform pg_temp.check_that((select count(*) from public.newest_products_by_store(page_size => 0)) = 3, 'page size is at least 1');
  perform pg_temp.check_that((select array_agg(distinct store) from public.newest_products_by_store(array['Alo','AE','Alo','Nope'], page_size => 2))
    = array['AE','Alo'], 'only the requested stores');
  perform pg_temp.check_that((select count(*) from public.newest_products_by_store(array['Alo','Alo'], page_size => 2)) = 2, 'a repeated store is read once');
  perform pg_temp.check_that((select count(*) from public.newest_products_by_store('{}')) = 0, 'an empty store list gives nothing, as in search_catalog');
  perform pg_temp.check_that((select count(*) from public.newest_products_by_store(array_fill('none'::text, array[49]) || 'AE'::text)) > 0, 'store 50 is read');
  perform pg_temp.check_that((select count(*) from public.newest_products_by_store(array_fill('none'::text, array[50]) || 'AE'::text)) = 0, 'store 51 is ignored');
end $$;

-- Pages: each store has its own cursor (the last id it got). A store with no more rows leaves the list.
do $$
declare
  wanted text[] := array['AE','ANF','Alo']; cur jsonb := '{}'; seen bigint[] := '{}'; page record; pages int := 0;
  whole bigint[];
begin
  select array_agg(id order by id) into whole from public.products where last_seen_at >= public.catalog_cutoff();
  loop
    for page in
      select w.s as store, array_agg(r.id) as ids, min(r.id) as last
      from unnest(wanted) w(s) left join public.newest_products_by_store(wanted, page_size => 8, cursors => cur) r on r.store = w.s
      group by w.s
    loop
      if page.last is null then
        wanted := array_remove(wanted, page.store);
      else
        seen := seen || page.ids;
        cur := cur || jsonb_build_object(page.store, page.last);
      end if;
    end loop;
    pages := pages + 1;
    exit when cardinality(wanted) = 0 or pages > 30;
  end loop;
  perform pg_temp.check_that(pages >= 4, 'the test reads several pages');
  perform pg_temp.check_that(cardinality(seen) = cardinality(whole), 'no repeated and no missing products (count)');
  perform pg_temp.check_that((select array_agg(x order by x) from unnest(seen) x) = whole, 'no repeated and no missing products');
end $$;

-- A store with no cursor starts from its newest row while another store is on its second page.
do $$
declare first_ae bigint; cur bigint;
begin
  select min(id) into cur from public.newest_products_by_store(array['ANF'], page_size => 5);
  select max(id) into first_ae from public.newest_products_by_store(array['AE'], page_size => 5);
  perform pg_temp.check_that((select max(id) from public.newest_products_by_store(array['AE','ANF'], page_size => 5,
    cursors => jsonb_build_object('ANF', cur)) where store = 'AE') = first_ae, 'no cursor means first page');
  perform pg_temp.check_that((select max(id) from public.newest_products_by_store(array['AE','ANF'], page_size => 5,
    cursors => jsonb_build_object('ANF', cur)) where store = 'ANF') < cur, 'the cursor moves its own store');
end $$;

-- A signed-in user can call it, with the table rights and row level security that the app has.
set local role authenticated;
do $$
begin
  perform pg_temp.check_that((select count(*) from public.newest_products_by_store(page_size => 2)) = 6, 'works as authenticated');
end $$;
reset role;

do $$
declare f constant text := 'public.newest_products_by_store(text[],text,text,text[],numeric,numeric,boolean,int,jsonb)';
begin
  perform pg_temp.check_that(has_function_privilege('authenticated', f, 'execute'), 'authenticated may call');
  perform pg_temp.check_that(not has_function_privilege('anon', f, 'execute'), 'anon may not call');
  perform pg_temp.check_that(not has_function_privilege('service_role', f, 'execute'), 'service_role may not call');
end $$;

select 'ALL NEWEST PRODUCTS CHECKS PASSED';
rollback;
