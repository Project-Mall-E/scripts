-- Checks for the size, size range, kids section and gender list filters. Run by size_kids_search_filters.sh,
-- which saves old_calls (the rows of calls with the old arguments) before the migration. Rolled back.
begin;

create function pg_temp.check_that(ok boolean, what text) returns void language plpgsql as $$
begin
  if not coalesce(ok, false) then raise exception 'FAILED: %', what; end if;
end $$;

-- Installed app versions: the same rows, in the same order.
do $$
declare r record; now_rows text;
begin
  for r in select * from old_calls loop
    execute r.sql into now_rows;
    perform pg_temp.check_that(now_rows is not distinct from r.result, 'old call changed: ' || r.sql || ' was ' || coalesce(r.result, '-') || ' now ' || coalesce(now_rows, '-'));
  end loop;
  perform pg_temp.check_that((select count(*) from old_calls where result is not null) = (select count(*) from old_calls), 'every old call gives rows');
end $$;

-- ids of one search, one feed call, in order.
create function pg_temp.found(genders text[] default null, sections text[] default null, ranges text[] default null,
  sizes jsonb default null, mode text default 'only', q text default '') returns bigint[] language sql as $$
  select coalesce(array_agg(id order by id), '{}') from public.search_catalog(q, page_size => 100,
    genders => genders, kids_sections => sections, size_ranges => ranges, sizes => sizes, match_mode => mode)
$$;
create function pg_temp.known(genders text[] default null, sections text[] default null, ranges text[] default null,
  sizes jsonb default null, q text default '') returns bigint[] language sql as $$
  select coalesce(array_agg(id order by id), '{}') from public.search_catalog(q, page_size => 100,
    genders => genders, kids_sections => sections, size_ranges => ranges, sizes => sizes, match_mode => 'prefer')
    where match_level = 0
$$;

do $$
declare
  womens_m jsonb := '[{"section":"womens","sizes":["letter:m"]}]';
  family jsonb := '[{"section":"womens","sizes":["numeric:16"]},{"section":"boys","sizes":["kids:8"]}]';
begin
  perform pg_temp.check_that((select facets from public.products where id = 1)
    @> array['size:letter:m', 'size:known', 'size:known:letter'], 'facets of a sized product');
  perform pg_temp.check_that(not (select facets from public.products where id = 1) @> array['size:letter:l'], 'a sold out size is not written');
  perform pg_temp.check_that((select facets from public.products where id = 12) @> array['size:letter:m', 'range:petite'], 'unknown stock is written');
  perform pg_temp.check_that((select facets from public.products where id = 10) @> array['size:known']
    and not (select facets from public.products where id = 10) && array['size:letter:m'], 'all sold out is data, not "no data"');
  perform pg_temp.check_that((select facets from public.products where id = 6) @> array['kids:boys'], 'kids section facet');
  perform pg_temp.check_that(not exists (select 1 from public.products where id in (3, 9) and facets::text like '%size:%'), 'no sizes, no size facets');

  -- Who: genders and kids sections are one list.
  perform pg_temp.check_that(pg_temp.found(genders => array['womens']) = '{1,2,3,4,10,11,12,13}', 'genders only');
  perform pg_temp.check_that(pg_temp.found(genders => array['womens'], mode => 'prefer') = '{1,2,3,4,9,10,11,12,13}', 'genders prefer keeps no gender');
  perform pg_temp.check_that(pg_temp.found(genders => array['womens', 'mens']) = '{1,2,3,4,5,10,11,12,13}', 'two genders');
  perform pg_temp.check_that(pg_temp.found(sections => array['girls']) = '{7}', 'kids section only');
  perform pg_temp.check_that(pg_temp.found(sections => array['girls'], mode => 'prefer') = '{7,8,9}', 'kids prefer: no section and no gender stay, boys and women leave');
  perform pg_temp.check_that(pg_temp.known(sections => array['girls']) = '{7}', 'kids prefer: only the girls item is a known match');
  perform pg_temp.check_that(pg_temp.found(genders => array['womens'], sections => array['boys']) = '{1,2,3,4,6,10,11,12,13}', 'gender or kids section');

  -- Size ranges.
  perform pg_temp.check_that(pg_temp.found(ranges => array['plus']) = '{2}', 'range only');
  perform pg_temp.check_that(pg_temp.found(ranges => array['plus'], mode => 'prefer') = '{1,2,3,4,5,6,7,8,9,10,11,13}', 'range prefer leaves out petite');
  perform pg_temp.check_that(pg_temp.found(ranges => array['plus', 'petite']) = '{2,12}', 'two ranges');

  -- Sizes, by section.
  perform pg_temp.check_that(pg_temp.found(sizes => womens_m) = '{1,12}', 'size only');
  -- 10 (sold out) and 13 (L) are known not to match. Bag (4), shoe (11), numeric (2) and other sections stay.
  perform pg_temp.check_that(pg_temp.found(sizes => womens_m, mode => 'prefer') = '{1,2,3,4,5,6,7,8,9,11,12}', 'size prefer');
  perform pg_temp.check_that(pg_temp.known(sizes => womens_m) = '{1,12}', 'size prefer known');
  perform pg_temp.check_that(pg_temp.found(sizes => family) = '{2,6}', 'two sections with their own sizes');
  perform pg_temp.check_that(pg_temp.found(sizes => '[{"section":"boys","sizes":["kids:8"]}]') = '{6}', 'boys 8 is not girls 8');
  perform pg_temp.check_that(pg_temp.found(sizes => '[{"section":"womens","sizes":["kids:8"]}]') = '{}', 'women do not match a child size');
  perform pg_temp.check_that(pg_temp.found(sizes => '[{"section":"kids","sizes":["KIDS:8"]}]') = '{6,7,8}', 'all kids, any letter case');
  perform pg_temp.check_that(pg_temp.found(sizes => '[{"sizes":["letter:l"]}]') = '{13}', 'a size with no section');
  perform pg_temp.check_that(pg_temp.found(sizes => '[]') = pg_temp.found() and pg_temp.found(genders => '{}', sections => '{}', ranges => '{}') = pg_temp.found(), 'empty lists are off');

  -- Together.
  perform pg_temp.check_that(pg_temp.found(genders => array['womens'], ranges => array['plus'], sizes => family) = '{2}', 'all filters');
  perform pg_temp.check_that(pg_temp.found(genders => array['womens'], sizes => womens_m, mode => 'prefer') = '{1,2,3,4,9,11,12}', 'gender and size, prefer');
  -- The same through a text query.
  perform pg_temp.check_that(pg_temp.found(sizes => womens_m, q => 'item') = '{1,12}', 'text search, only');
  perform pg_temp.check_that(pg_temp.found(sizes => womens_m, mode => 'prefer', q => 'item') = '{1,2,3,4,5,6,7,8,9,11,12}', 'text search, prefer');
  -- The old gender argument joins the lists.
  perform pg_temp.check_that((select array_agg(id order by id) from public.search_catalog('', gender => 'mens', kids_sections => array['boys'])) = '{5,6,13}', 'old gender with a new list');
end $$;

-- Every page of search and feed, joined, is the one full result: no product twice, none missed, matches first.
do $$
declare
  womens_m jsonb := '[{"section":"womens","sizes":["letter:m"]}]';
  q text; mode text; size int; pool int; last record;
  whole bigint[]; seen bigint[]; page record; cur jsonb; n int; got int; levels int[];
begin
  foreach q in array array['', 'item'] loop
    foreach mode in array array['only', 'prefer'] loop
      select array_agg(id), array_agg(match_level) into whole, levels
        from public.search_catalog(q, page_size => 100, sizes => womens_m, match_mode => mode);
      perform pg_temp.check_that(levels = (select array_agg(l order by l) from unnest(levels) l), 'matches first ' || mode || q);
      for size in 1..4 loop
        seen := '{}'; last := null; n := 0;
        loop
          got := 0;
          for page in select * from public.search_catalog(q, page_size => size, sizes => womens_m, match_mode => mode,
              cursor_rank => case when n > 0 then (cur ->> 'rank')::real end, cursor_id => (cur ->> 'id')::bigint,
              cursor_match => (cur ->> 'match')::int) loop
            seen := seen || page.id; got := got + 1;
            cur := jsonb_build_object('rank', page.rank, 'id', page.id, 'match', page.match_level);
          end loop;
          n := n + 1;
          exit when got = 0 or n > 20;
        end loop;
        cur := null;
        perform pg_temp.check_that(seen = whole, format('search pages %s "%s" size %s: %s vs %s', mode, q, size, seen, whole));
      end loop;
    end loop;
  end loop;

  foreach mode in array array['only', 'prefer'] loop
    foreach pool in array array[null, 3]::int[] loop
      select array_agg(id), array_agg(match_level) into whole, levels from public.shuffled_products_by_store(
        7, stores => array['S'], page_size => 100, sizes => womens_m, match_mode => mode, recent_pool => pool);
      perform pg_temp.check_that(levels = (select array_agg(l order by l) from unnest(levels) l), 'feed matches first ' || mode);
      perform pg_temp.check_that((select array_agg(x order by x) from unnest(whole) x)
        = case mode when 'only' then '{1}'::bigint[] else '{1,2,3,4,5,9,11}' end, 'feed rows ' || mode || ' ' || whole::text);
      for size in 1..4 loop
        seen := '{}'; cur := null; n := 0;
        loop
          got := 0;
          for page in select * from public.shuffled_products_by_store(7, stores => array['S'], page_size => size,
              sizes => womens_m, match_mode => mode, recent_pool => pool, cursors => cur) loop
            seen := seen || page.id; got := got + 1;
            last := page;
          end loop;
          exit when got = 0 or n > 20;
          cur := jsonb_build_object('S', jsonb_build_object('id', last.id, 'floor', last.pool_floor, 'match', last.match_level));
          n := n + 1;
        end loop;
        perform pg_temp.check_that(seen = whole, format('feed pages %s pool %s size %s: %s vs %s', mode, pool, size, seen, whole));
      end loop;
    end loop;
  end loop;
end $$;

-- Counts: each new group leaves out its own filter and applies the others.
create function pg_temp.n(f text, v text, genders text[] default null, sections text[] default null,
  ranges text[] default null, sizes jsonb default null, mode text default 'only') returns bigint language sql as $$
  select coalesce((select n from public.search_catalog_facets('', genders => genders, kids_sections => sections,
    size_ranges => ranges, sizes => sizes, match_mode => mode) where facet = f and value = v), 0)
$$;
do $$
declare womens_m jsonb := '[{"section":"womens","sizes":["letter:m"]}]';
begin
  perform pg_temp.check_that(pg_temp.n('size', 'letter:m') = 3, 'size count: products 1, 5, 12');
  perform pg_temp.check_that(pg_temp.n('size', 'letter:l', sizes => womens_m) = 1, 'size count ignores the size filter');
  perform pg_temp.check_that(pg_temp.n('size', 'letter:m', genders => array['womens']) = 2, 'size count applies gender');
  perform pg_temp.check_that(pg_temp.n('size', 'letter:m', ranges => array['petite']) = 1, 'size count applies range');
  perform pg_temp.check_that(pg_temp.n('size', 'known') = 0 and pg_temp.n('size', 'known:letter') = 0, 'markers are not sizes');
  perform pg_temp.check_that(pg_temp.n('size_range', 'plus', ranges => array['petite']) = 1, 'range count ignores the range filter');
  perform pg_temp.check_that(pg_temp.n('size_range', 'plus', sizes => womens_m) = 0
    and pg_temp.n('size_range', 'petite', sizes => womens_m) = 1, 'range count applies size');
  perform pg_temp.check_that(pg_temp.n('kids_section', 'girls', sections => array['boys']) = 1, 'section count ignores the section filter');
  perform pg_temp.check_that(pg_temp.n('kids_section', 'girls', genders => array['womens']) = 1, 'section count ignores genders');
  perform pg_temp.check_that(pg_temp.n('kids_section', 'girls', ranges => array['plus']) = 0, 'section count applies range');
  perform pg_temp.check_that(pg_temp.n('gender', 'mens', sections => array['boys']) = 2, 'gender count ignores sections');
  perform pg_temp.check_that(pg_temp.n('store', 'S', sizes => womens_m) = 1 and pg_temp.n('store', 'S', sizes => womens_m, mode => 'prefer') = 7, 'other groups apply size');
end $$;

-- A combined label is saved as one entry for each size, with the same label and stock.
insert into public.products (id, store, item_name, item_link, sizes) overriding system value
  select id, 'S', 'item ' || id, 'https://x/' || id, jsonb_agg(
    jsonb_build_object('label', label, 'system', 'letter', 'value', v, 'in_stock', in_stock))
  from (values (100, 'XS/S', 'XS', true), (100, 'XS/S', 'S', true),
    (101, 'XS/S', 'XS', false), (101, 'XS/S', 'S', false)) t (id, label, v, in_stock)
  group by id;
do $$
begin
  perform pg_temp.check_that(pg_temp.found(sizes => '[{"sizes":["letter:xs"]}]') = '{100}', 'XS/S matches XS');
  perform pg_temp.check_that(pg_temp.found(sizes => '[{"sizes":["letter:s"]}]') = '{100}', 'XS/S matches S');
end $$;

-- Bad input is an error, not a wider result.
do $$
declare call text;
begin
  foreach call in array array[
    $q$select * from public.search_catalog('', match_mode => 'strict')$q$,
    $q$select * from public.search_catalog('', sizes => '[{"section":"woman","sizes":["letter:m"]}]')$q$,
    $q$select * from public.search_catalog('', sizes => '{"section":"womens"}')$q$,
    $q$select * from public.search_catalog('', genders => array['womens'], match_mode => 'prefer', cursor_rank => 0, cursor_id => 5)$q$,
    $q$select * from public.shuffled_products_by_store(1, genders => array['womens'], match_mode => 'prefer', cursors => '{"S":{"id":1}}')$q$
  ] loop
    begin
      execute call;
    exception when invalid_parameter_value then
      continue;
    end;
    raise exception 'FAILED: no error for %', call;
  end loop;
end $$;

-- The app role can run all three with the new arguments; anon cannot.
set local role authenticated;
select count(*) from public.search_catalog('item', genders => array['womens'], match_mode => 'prefer');
select count(*) from public.search_catalog_facets('', sizes => '[{"section":"womens","sizes":["letter:m"]}]');
select count(*) from public.shuffled_products_by_store(1, size_ranges => array['plus']);
reset role;
do $$
declare f record;
begin
  for f in select p.oid, p.proname from pg_proc p where p.proname in ('search_catalog', 'search_catalog_facets', 'shuffled_products_by_store') loop
    perform pg_temp.check_that(has_function_privilege('authenticated', f.oid, 'execute'), 'authenticated ' || f.proname);
    perform pg_temp.check_that(not has_function_privilege('anon', f.oid, 'execute'), 'anon ' || f.proname);
  end loop;
  perform pg_temp.check_that(not has_function_privilege('service_role', (select oid from pg_proc where proname = 'shuffled_products_by_store'), 'execute')
    or (select rolbypassrls and rolsuper from pg_roles where rolname = 'service_role'), 'feed is not for service_role');
  perform pg_temp.check_that((select count(*) from pg_proc where proname in ('search_catalog', 'search_catalog_facets', 'shuffled_products_by_store')) = 3, 'one function of each name');
end $$;

rollback;
