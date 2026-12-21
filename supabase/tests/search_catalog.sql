-- Checks for search_catalog and search_catalog_facets. Run on a database that has the schemas and migrations
-- applied (see supabase/tests/run.sh). Everything is rolled back. A failed check raises an exception.
begin;

create function pg_temp.check_that(ok boolean, what text) returns void language plpgsql as $$
begin
  if not coalesce(ok, false) then raise exception 'FAILED: %', what; end if;
end $$;

-- Fixture: distinct names, stores, prices and tags so each test can tell products apart.
insert into public.products (id, store, item_name, item_link, price_amount, original_price_amount, item_descriptions, description, brand)
overriding system value values
  (1, 'AE', 'Mens Red Hoodie',        'https://x/1', 40, null, array['soft fleece'], null, null),
  (2, 'AE', 'Womens Red Dress',       'https://x/2', 60, 90,   array['evening wear'], null, null),
  (3, 'AE', 'Womens Blue Hoodie',     'https://x/3', 50, null, array['cotton'], null, null),
  (4, 'ANF', 'Womens Green Cardigan', 'https://x/4', 70, 100,  array['knit'], null, null),
  (5, 'ANF', 'Mens Blue Jeans',       'https://x/5', 80, null, array['denim'], 'a red stitched label', 'Acme'),
  (6, 'ANF', 'Red Scarf',             'https://x/6', 15, null, array[]::text[], null, null);

insert into public.product_enrichment (product_id, content_hash, tags, search_terms, enrichment_model, enrichment_version) values
  (1, 'h', '{"gender":"mens","category":"tops","subcategory":"hoodie","colour_family":"red"}', array['sweatshirt'], 'm', 1),
  (2, 'h', '{"gender":"womens","category":"dresses","subcategory":"dress","colour_family":"red"}', array[]::text[], 'm', 1),
  (3, 'h', '{"gender":"womens","category":"tops","subcategory":"hoodie","colour_family":"blue"}', array[]::text[], 'm', 1),
  (4, 'h', '{"gender":"womens","category":"tops","subcategory":"cardigan","colour_family":"green"}', array[]::text[], 'm', 1),
  (5, 'h', '{"gender":"mens","category":"bottoms","subcategory":"jeans","colour_family":"blue"}', array[]::text[], 'm', 1);

create function pg_temp.ids(q text, variadic extra text[] default '{}') returns bigint[] language sql as $$
  select coalesce(array_agg(id order by id), '{}') from public.search_catalog(q, page_size => 100)
$$;

do $$
declare r bigint[];
begin
  -- The search document is built from the LLM tags (search term "sweatshirt" is not in the name).
  perform pg_temp.check_that(pg_temp.ids('sweatshirt') = array[1]::bigint[], 'search_terms are searchable');
  -- All words must match.
  perform pg_temp.check_that(pg_temp.ids('red dress') = array[2]::bigint[], 'red dress returns only the red dress');
  r := pg_temp.ids('red');
  perform pg_temp.check_that(r @> array[1,2,6]::bigint[], 'red returns every red product');
  -- A word is matched whole: "men" is not inside "Womens".
  perform pg_temp.check_that(pg_temp.ids('men') = array[1,5]::bigint[], 'men does not match Womens');
  -- Name outranks description: product 6 is named red, product 5 has red only in the description.
  perform pg_temp.check_that((select id from public.search_catalog('red', page_size => 100) order by rank desc, id desc offset 3 limit 1) = 5,
    'a description-only match ranks after name matches');
  -- Typo fallback when full text returns few rows.
  perform pg_temp.check_that(pg_temp.ids('hoody') @> array[1,3]::bigint[], 'hoody finds hoodies');
  perform pg_temp.check_that(pg_temp.ids('cardign') = array[4]::bigint[], 'cardign finds the cardigan');
  -- Typo matches come after full-text matches.
  perform pg_temp.check_that((select id from public.search_catalog('hoodie', page_size => 100) limit 1) in (1, 3), 'hoodie full-text match first');
  -- Synonym expansion (pants <-> trousers) and nothing for unknown words.
  insert into public.products (id, store, item_name, item_link, price_amount) overriding system value
    values (7, 'AE', 'Wide Trousers', 'https://x/7', 55);
  perform pg_temp.check_that(pg_temp.ids('pants') = array[7]::bigint[], 'pants finds trousers through search_synonyms');
  -- A typo match must account for every word: "red hoody" finds the red hoodie, not the blue one or the red dress.
  perform pg_temp.check_that(pg_temp.ids('red hoody') = array[1]::bigint[], 'typo fallback keeps all words');
  perform pg_temp.check_that(pg_temp.ids('red dress') = array[2]::bigint[] and not pg_temp.ids('red dress') @> array[1]::bigint[], 'red dress does not return other dresses');
  perform pg_temp.check_that(pg_temp.ids('zzzz') = '{}'::bigint[], 'no match returns nothing');
  -- Quoted phrase and minus skip synonyms but still work.
  perform pg_temp.check_that(pg_temp.ids('red -dress') @> array[1,6]::bigint[] and not pg_temp.ids('red -dress') @> array[2]::bigint[], 'minus removes a word');
  -- Hostile input does not raise.
  perform count(*) from public.search_catalog('%_\ "' || repeat('a', 500) || '''; drop table x;--');
  perform count(*) from public.search_catalog('the');
end $$;

do $$
begin
  -- Filters, each alone.
  perform pg_temp.check_that((select array_agg(id order by id) from public.search_catalog('red', stores => array['ANF'])) = array[5,6]::bigint[], 'store filter');
  perform pg_temp.check_that((select array_agg(id order by id) from public.search_catalog('hoodie', gender => 'womens')) = array[3]::bigint[], 'gender filter');
  perform pg_temp.check_that((select array_agg(id order by id) from public.search_catalog('red', category => 'dresses')) = array[2]::bigint[], 'category filter');
  perform pg_temp.check_that((select array_agg(id order by id) from public.search_catalog('hoodie', colours => array['blue'])) = array[3]::bigint[], 'colour filter');
  perform pg_temp.check_that((select array_agg(id order by id) from public.search_catalog('red', price_min => 50)) = array[2,5]::bigint[], 'price min');
  perform pg_temp.check_that((select array_agg(id order by id) from public.search_catalog('red', price_max => 40)) = array[1,6]::bigint[], 'price max');
  perform pg_temp.check_that((select array_agg(id order by id) from public.search_catalog('red', only_on_sale => true)) = array[2]::bigint[], 'on sale filter');
  -- Filters together; empty query browses with filters.
  perform pg_temp.check_that((select array_agg(id order by id) from public.search_catalog('', gender => 'mens', price_max => 50)) = array[1]::bigint[], 'empty query with filters');
  perform pg_temp.check_that((select count(*) from public.search_catalog('')) = 7, 'empty query without filters lists products');
end $$;

do $$
declare seen bigint[] := '{}'; page bigint[]; c_rank real := null; c_id bigint := null; whole bigint[]; n int := 0;
begin
  -- Keyset paging: pages of 2 over "red" give every row once, in the same order as one big page.
  select array_agg(id order by rank desc, id desc) into whole from public.search_catalog('red', page_size => 100);
  loop
    select array_agg(id order by rank desc, id desc) into page from public.search_catalog('red', page_size => 2, cursor_rank => c_rank, cursor_id => c_id);
    exit when page is null;
    seen := seen || page;
    select rank, id into c_rank, c_id from public.search_catalog('red', page_size => 100)
      where id = page[cardinality(page)];
    n := n + 1;
    exit when n > 10;
  end loop;
  perform pg_temp.check_that(n >= 2 and seen = whole, 'pages joined equal the single page, no repeats');
end $$;

do $$
begin
  -- Facets: store counts ignore the store filter; colour counts respect the gender filter.
  perform pg_temp.check_that((select n from public.search_catalog_facets('red') where facet = 'store' and value = 'AE') = 2, 'store facet count');
  perform pg_temp.check_that((select n from public.search_catalog_facets('red', stores => array['ANF']) where facet = 'store' and value = 'AE') = 2, 'store facet ignores its own filter');
  perform pg_temp.check_that((select n from public.search_catalog_facets('red', gender => 'mens') where facet = 'colour' and value = 'red') = 1, 'colour facet respects gender filter');
  perform pg_temp.check_that((select n from public.search_catalog_facets('') where facet = 'gender' and value = 'womens') = 3, 'gender facet count');
  perform pg_temp.check_that((select n from public.search_catalog_facets('') where facet = 'on_sale') = 2, 'on sale count');
end $$;

do $$
begin
  -- Updating the tags rebuilds the document and facets.
  update public.product_enrichment set tags = '{"gender":"kids","category":"tops","colour_family":"green"}' where product_id = 3;
  perform pg_temp.check_that((select facets from public.products where id = 3) @> array['gender:kids', 'colour:green'], 'facets follow enrichment');
  perform pg_temp.check_that(pg_temp.ids('green') @> array[3,4]::bigint[], 'search_doc follows enrichment');
  update public.products set item_name = 'Womens Blue Parka' where id = 3;
  perform pg_temp.check_that(pg_temp.ids('parka') = array[3]::bigint[], 'search_doc follows the name');
  delete from public.product_enrichment where product_id = 3;
  perform pg_temp.check_that((select facets from public.products where id = 3) = '{}', 'facets cleared with enrichment');
end $$;

-- Hidden products: a row not seen for catalog_stale_days() (default 30) is not returned; the row stays.
do $$
declare before_ids bigint[];
begin
  perform pg_temp.check_that(public.catalog_stale_days() = 30, 'default limit is 30 days');
  -- Product 6 (Red Scarf) was last seen 31 days ago, product 5 29 days ago.
  update public.products set last_seen_at = now() - interval '31 days' where id = 6;
  update public.products set last_seen_at = now() - interval '29 days' where id = 5;
  perform pg_temp.check_that(not pg_temp.ids('red') @> array[6]::bigint[], 'search hides a stale product');
  perform pg_temp.check_that(pg_temp.ids('red') @> array[5]::bigint[], 'search keeps a product seen 29 days ago');
  perform pg_temp.check_that(not pg_temp.ids('') @> array[6]::bigint[], 'empty query hides a stale product');
  perform pg_temp.check_that(not pg_temp.ids('scarv') @> array[6]::bigint[], 'typo match hides a stale product');
  perform pg_temp.check_that((select count(*) from public.products where id = 6) = 1, 'the stale row stays in the table');
  perform pg_temp.check_that(not exists (select 1 from public.products_with_tags where id = 6), 'view hides a stale product');
  perform pg_temp.check_that(exists (select 1 from public.products_with_tags where id = 5), 'view keeps a recent product');
  perform pg_temp.check_that((select coalesce(sum(n), 0) from public.search_catalog_facets('') where facet = 'store' and value = 'ANF') = 2,
    'facet counts skip the stale product');
  perform pg_temp.check_that((select hidden from public.hidden_product_counts() where store = 'ANF') = 1
    and not exists (select 1 from public.hidden_product_counts() where store = 'AE'), 'hidden count per store');
  -- A later upsert makes it visible again.
  perform public.upsert_product_from_json('{"item_link":"https://x/6","store":"ANF","item_name":"Red Scarf","price_amount":15}'::jsonb);
  perform pg_temp.check_that(pg_temp.ids('red') @> array[6]::bigint[], 'an upsert makes the product visible again');
  perform pg_temp.check_that(exists (select 1 from public.products_with_tags where id = 6), 'view shows it again');
  perform pg_temp.check_that(not exists (select 1 from public.hidden_product_counts() where store = 'ANF'), 'hidden count back to none');
  -- The limit is a setting.
  perform set_config('app.catalog_stale_days', '10', true);
  perform pg_temp.check_that(not pg_temp.ids('red') @> array[5]::bigint[], 'a smaller limit hides product 5');
  perform set_config('app.catalog_stale_days', '60', true);
  perform pg_temp.check_that(pg_temp.ids('red') @> array[5]::bigint[], 'a larger limit shows it');
  perform set_config('app.catalog_stale_days', '', true);
  perform pg_temp.check_that(public.catalog_stale_days() = 30, 'empty setting falls back to 30');
end $$;

-- Roles: signed-in users may call both functions; anon may not.
do $$
begin
  perform pg_temp.check_that(has_function_privilege('authenticated', 'public.search_catalog(text,text[],text,text,text[],numeric,numeric,boolean,int,real,bigint)', 'execute'), 'authenticated may search');
  perform pg_temp.check_that(not has_function_privilege('anon', 'public.search_catalog(text,text[],text,text,text[],numeric,numeric,boolean,int,real,bigint)', 'execute'), 'anon may not search');
  perform pg_temp.check_that(has_function_privilege('authenticated', 'public.search_catalog_facets(text,text[],text,text,text[],numeric,numeric,boolean)', 'execute'), 'authenticated may read facets');
end $$;

select 'ALL SEARCH CHECKS PASSED';
rollback;
