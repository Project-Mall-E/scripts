-- A first search for a word took 5 seconds or more, and anon may use 6. Almost all of that time is reading the
-- wide rows of products from disk: a first "shirt" search took 8.7 s, and the same search right after took
-- 0.4 s with the same 15,456 buffers. search_catalog and search_catalog_facets now scan the narrow table
-- product_search, and read products only for the rows that they return. Same results, same order.
-- Safe to run twice. Do not deploy during a scrape. Check: supabase/tests/search_narrow_table.sh
-- Rollback: supabase/rollbacks/20270101160000_search_narrow_table.down.sql

-- What a search and the filter counts read for each matching product. A row of products is about 2 KB, and
-- after a pause the database must read thousands of them from disk again before it can rank a common word.
-- This copy is about 400 bytes for each product. The trigger below keeps it equal to products.
create table if not exists public.product_search (
  id bigint primary key references public.products (id) on delete cascade,
  store text not null,
  item_name text not null,
  price_amount numeric(12, 2),
  on_sale boolean,
  last_seen_at timestamptz not null,
  facets text[] not null,
  search_doc tsvector
) with (fillfactor = 80); -- every scrape moves last_seen_at: leave room, so rows stay in their page
alter table public.product_search enable row level security;
revoke all on public.product_search from public, anon, authenticated;
grant select on public.product_search to anon, authenticated;
grant all on public.product_search to service_role;
drop policy if exists product_search_select on public.product_search;
create policy product_search_select on public.product_search for select to anon, authenticated using (true);

create or replace function public.products_copy_to_search()
returns trigger
language plpgsql
set search_path = public, pg_catalog
as $f$
begin
  insert into public.product_search as s (id, store, item_name, price_amount, on_sale, last_seen_at, facets, search_doc)
  values (new.id, new.store, new.item_name, new.price_amount, new.on_sale, new.last_seen_at, new.facets, new.search_doc)
  on conflict (id) do update set
    store = excluded.store, item_name = excluded.item_name, price_amount = excluded.price_amount,
    on_sale = excluded.on_sale, last_seen_at = excluded.last_seen_at, facets = excluded.facets,
    search_doc = excluded.search_doc
  -- Most product updates change none of these values.
  where (s.store, s.item_name, s.price_amount, s.on_sale, s.last_seen_at, s.facets, s.search_doc)
    is distinct from (excluded.store, excluded.item_name, excluded.price_amount, excluded.on_sale,
      excluded.last_seen_at, excluded.facets, excluded.search_doc);
  return null;
end;
$f$;
revoke execute on function public.products_copy_to_search() from public, anon, authenticated;
grant execute on function public.products_copy_to_search() to service_role;

-- No column list: a "before" trigger can change facets and search_doc in an update that does not name them.
drop trigger if exists trg_products_copy_to_search on public.products;
create trigger trg_products_copy_to_search
  after insert or update on public.products
  for each row execute function public.products_copy_to_search();

insert into public.product_search (id, store, item_name, price_amount, on_sale, last_seen_at, facets, search_doc)
select id, store, item_name, price_amount, on_sale, last_seen_at, facets, search_doc from public.products
order by id -- products of one store and kind stay together, so one word needs fewer pages
on conflict (id) do nothing;

create index if not exists idx_product_search_doc on public.product_search using gin (search_doc);
-- For the typo match of a search.
create index if not exists idx_product_search_name_trgm on public.product_search using gin (item_name gin_trgm_ops);
analyze public.product_search;

create or replace function public.search_catalog(
  q text,
  stores text[] default null,
  gender text default null,
  category text default null,
  colours text[] default null,
  price_min numeric default null,
  price_max numeric default null,
  only_on_sale boolean default null,
  page_size int default 40,
  cursor_rank real default null,
  cursor_id bigint default null,
  genders text[] default null,
  kids_sections text[] default null,
  size_ranges text[] default null,
  sizes jsonb default null,
  match_mode text default 'only',
  cursor_match int default null
)
returns table (
  id bigint,
  store text,
  item_name text,
  item_image_link text,
  item_image_links text[],
  item_link text,
  price_text text,
  price numeric,
  original_price numeric,
  on_sale boolean,
  item_descriptions text[],
  tags jsonb,
  style_group_id text,
  color_name text,
  rank real,
  match_level int
)
language plpgsql
stable
security invoker
set search_path = public, extensions, pg_catalog
as $func$
declare
  lim int := greatest(1, least(coalesce(page_size, 40), 100));
  tsq tsquery := public.search_catalog_tsquery(q);
  cleaned text := lower(trim(left(coalesce(q, ''), 200)));
  use_typo boolean := false;
  cutoff timestamptz := public.catalog_cutoff();
  -- Query words that are not stop words. A typo match must still account for every one of them.
  toks text[] := (select coalesce(array_agg(t), '{}') from unnest(regexp_split_to_array(lower(trim(left(coalesce(q, ''), 200))), '\s+')) t
                  where numnode(websearch_to_tsquery('english', t)) > 0);
  fts_count int;
  facet_gender text[] := case when gender is null or cardinality(genders) > 0 or cardinality(kids_sections) > 0
    then null else array['gender:' || gender] end;
  facet_category text[] := case when category is null then null else array['category:' || category] end;
  facet_colours text[];
  prefer boolean := coalesce(match_mode, 'only') = 'prefer';
  flt public.catalog_filter;
  -- False for a call with no list filter: then no level is computed.
  listed boolean := false;
begin
  if coalesce(match_mode, 'only') not in ('only', 'prefer') then
    raise exception 'match_mode must be only or prefer' using errcode = '22023';
  end if;
  if genders is not null or kids_sections is not null or size_ranges is not null or sizes is not null then
    flt := public.catalog_filter(
      case when (cardinality(genders) > 0 or cardinality(kids_sections) > 0) and gender is not null
        then array_append(genders, gender) else genders end,
      kids_sections, size_ranges, sizes);
    listed := flt.who is not null or flt.ranges is not null or flt.sized;
  end if;
  prefer := prefer and listed;
  if prefer and cursor_rank is not null and cursor_match is null then
    raise exception 'pass cursor_match (match_level of the last row) with match_mode prefer' using errcode = '22023';
  end if;
  -- Bound the filter lists: they are checked against every row. unnest also flattens a nested array.
  stores := case when stores is not null then array(select s from unnest(stores) s limit 50) end;
  colours := case when colours is not null then array(select c from unnest(colours) c limit 50) end;
  facet_colours := (select array_agg('colour:' || c) from unnest(colours) c);
  if tsq is not null and cleaned <> '' then
    -- Plain count (no LIMIT): with a LIMIT the planner prefers a table scan when matches are rare.
    select count(*) into fts_count from (
      select 1 from public.product_search p
      where p.last_seen_at >= cutoff
        and p.search_doc @@ tsq
        and (stores is null or p.store = any (stores))
        and (facet_gender is null or p.facets @> facet_gender)
        and (facet_category is null or p.facets @> facet_category)
        and (facet_colours is null or p.facets && facet_colours)
        and (price_min is null or p.price_amount >= price_min)
        and (price_max is null or p.price_amount <= price_max)
        and (not coalesce(only_on_sale, false) or p.on_sale)
        and (not listed or public.catalog_match_level(p.facets, flt) <= case when prefer then 1 else 0 end)
    ) few;
    use_typo := fts_count < 5 and cleaned !~ '["-]' and cleaned !~ '\mor\M';  -- no typo guess for operator queries
  end if;

  return query
  select
    p.id, p.store, p.item_name, p.item_image_link, p.item_image_links, p.item_link, p.price_text,
    p.price_amount, p.original_price_amount, p.on_sale, p.item_descriptions,
    coalesce((
      select jsonb_agg(jsonb_build_object('id', t.id, 'name', t.name) order by t.name)
      from public.product_tags pt join public.tags t on t.id = pt.tag_id where pt.product_id = p.id
    ), '[]'::jsonb),
    p.style_group_id,
    coalesce(p.color_name, (select e.tags ->> 'colour_family' from public.product_enrichment e where e.product_id = p.id)),
    m.score,
    m.lvl
  from (
    -- Pick the ids of the page first, then read only those rows from the table.
    -- Empty query: idx_products_listing has every column used here, so the table is not read. The known
    -- matches and, with "prefer", the products with no data are each read newest first, so both can stop early.
    (
      select c.id, 0::real as score, 0 as lvl
      from public.products c
      where cleaned = ''
        and c.last_seen_at >= cutoff
        and (stores is null or c.store = any (stores))
        and (facet_gender is null or c.facets @> facet_gender)
        and (facet_category is null or c.facets @> facet_category)
        and (facet_colours is null or c.facets && facet_colours)
        and (price_min is null or c.price_amount >= price_min)
        and (price_max is null or c.price_amount <= price_max)
        and (not coalesce(only_on_sale, false) or c.on_sale)
        and (not listed or public.catalog_match_level(c.facets, flt) = 0)
        and (cursor_rank is null or (coalesce(cursor_match, 0) = 0 and (0::real, c.id) < (cursor_rank, cursor_id)))
      order by c.id desc
      limit lim
    )
    union all
    (
      select c.id, 0::real as score, 1 as lvl
      from public.products c
      where prefer and cleaned = ''
        and c.last_seen_at >= cutoff
        and (stores is null or c.store = any (stores))
        and (facet_gender is null or c.facets @> facet_gender)
        and (facet_category is null or c.facets @> facet_category)
        and (facet_colours is null or c.facets && facet_colours)
        and (price_min is null or c.price_amount >= price_min)
        and (price_max is null or c.price_amount <= price_max)
        and (not coalesce(only_on_sale, false) or c.on_sale)
        and public.catalog_match_level(c.facets, flt) = 1
        and (cursor_rank is null or cursor_match = 0 or (0::real, c.id) < (cursor_rank, cursor_id))
      order by c.id desc
      limit lim
    )
    union all
    (
      select s.id, s.score, s.lvl
      from (
        select
          c.id,
          (case
             when tsq is not null and c.search_doc @@ tsq then 1 + ts_rank_cd(c.search_doc, tsq, 1)
             when tsq is not null then word_similarity(cleaned, c.item_name)
             else 0
           end)::real as score,
          case when listed then public.catalog_match_level(c.facets, flt) else 0 end as lvl
        from public.product_search c
        where cleaned <> ''
          and c.last_seen_at >= cutoff
          and (
            (tsq is not null and c.search_doc @@ tsq)
            or (use_typo and cleaned <% c.item_name and not exists (
                  select 1 from unnest(toks) w
                  where not (c.search_doc @@ websearch_to_tsquery('english', w) or w <% c.item_name)))
          )
          and (stores is null or c.store = any (stores))
          and (facet_gender is null or c.facets @> facet_gender)
          and (facet_category is null or c.facets @> facet_category)
          and (facet_colours is null or c.facets && facet_colours)
          and (price_min is null or c.price_amount >= price_min)
          and (price_max is null or c.price_amount <= price_max)
          and (not coalesce(only_on_sale, false) or c.on_sale)
      ) s
      where s.lvl <= case when prefer then 1 else 0 end
        and (cursor_rank is null or s.lvl > coalesce(cursor_match, 0)
          or (s.lvl = coalesce(cursor_match, 0) and (s.score, s.id) < (cursor_rank, cursor_id)))
      order by s.lvl, s.score desc, s.id desc
      limit lim
    )
  ) m
  join public.products p on p.id = m.id
  order by m.lvl, m.score desc, m.id desc
  limit lim;
end;
$func$;

-- Counts for filter chips. Each filter group is counted with the other filters applied but not its own, so the
-- chips for a group show what choosing another value would give. Same query and typo rule as search_catalog.
-- facet is one of store, gender, category, colour, on_sale.
create or replace function public.search_catalog_facets(
  q text,
  stores text[] default null,
  gender text default null,
  category text default null,
  colours text[] default null,
  price_min numeric default null,
  price_max numeric default null,
  only_on_sale boolean default null,
  genders text[] default null,
  kids_sections text[] default null,
  size_ranges text[] default null,
  sizes jsonb default null,
  match_mode text default 'only'
)
returns table (facet text, value text, n bigint)
language plpgsql
stable
security invoker
set search_path = public, extensions, pg_catalog
set work_mem = '4MB'
as $func$
declare
  tsq tsquery := public.search_catalog_tsquery(q);
  cleaned text := lower(trim(left(coalesce(q, ''), 200)));
  use_typo boolean := false;
  cutoff timestamptz := public.catalog_cutoff();
  -- Query words that are not stop words. A typo match must still account for every one of them.
  toks text[] := (select coalesce(array_agg(t), '{}') from unnest(regexp_split_to_array(lower(trim(left(coalesce(q, ''), 200))), '\s+')) t
                  where numnode(websearch_to_tsquery('english', t)) > 0);
  fts_count int;
  prefer boolean := coalesce(match_mode, 'only') = 'prefer';
  flt public.catalog_filter;
  -- False for a call with no list filter: then no level is computed.
  listed boolean := false;
  -- The worst level that stays in the result.
  allowed int;
begin
  if coalesce(match_mode, 'only') not in ('only', 'prefer') then
    raise exception 'match_mode must be only or prefer' using errcode = '22023';
  end if;
  if genders is not null or kids_sections is not null or size_ranges is not null or sizes is not null then
    flt := public.catalog_filter(
      case when (cardinality(genders) > 0 or cardinality(kids_sections) > 0) and gender is not null
        then array_append(genders, gender) else genders end,
      kids_sections, size_ranges, sizes);
    listed := flt.who is not null or flt.ranges is not null or flt.sized;
  end if;
  prefer := prefer and listed;
  allowed := case when prefer then 1 else 0 end;
  -- Bound the filter lists: they are checked against every row. unnest also flattens a nested array.
  stores := case when stores is not null then array(select s from unnest(stores) s limit 50) end;
  colours := case when colours is not null then array(select c from unnest(colours) c limit 50) end;
  if tsq is not null and cleaned <> '' then
    select count(*) into fts_count from (
      select 1 from public.product_search p where p.last_seen_at >= cutoff and p.search_doc @@ tsq
    ) few;
    use_typo := fts_count < 5 and cleaned !~ '["-]' and cleaned !~ '\mor\M';  -- no typo guess for operator queries
  end if;

  return query
  with hits as (
    select p.store, p.facets, p.price_amount, p.on_sale
    from public.product_search p
    where cleaned = '' and p.last_seen_at >= cutoff
    union all
    select p.store, p.facets, p.price_amount, p.on_sale
    from public.product_search p
    where cleaned <> '' and p.last_seen_at >= cutoff
      and ((tsq is not null and p.search_doc @@ tsq)
       or (use_typo and cleaned <% p.item_name and not exists (
             select 1 from unnest(toks) w
             where not (p.search_doc @@ websearch_to_tsquery('english', w) or w <% p.item_name))))
  ),
  flags as (
    select
      h.*,
      (stores is null or h.store = any (stores)) as ok_store,
      ((gender is null or cardinality(genders) > 0 or cardinality(kids_sections) > 0
        or h.facets @> array['gender:' || gender])
        and public.catalog_who_level(h.facets, flt) <= allowed) as ok_gender,
      public.catalog_range_level(h.facets, flt) <= allowed as ok_range,
      public.catalog_size_level(h.facets, flt) <= allowed as ok_size,
      (category is null or h.facets @> array['category:' || category]) as ok_category,
      (colours is null or h.facets && (select array_agg('colour:' || c) from unnest(colours) c)) as ok_colour,
      ((price_min is null or h.price_amount >= price_min) and (price_max is null or h.price_amount <= price_max)) as ok_price,
      (not coalesce(only_on_sale, false) or h.on_sale) as ok_sale
    from hits h
  )
  select 'store'::text, f.store, count(*)
    from flags f
    where f.ok_gender and f.ok_category and f.ok_colour and f.ok_price and f.ok_sale and f.ok_range and f.ok_size
    group by f.store
  union all
  -- One pass over the facet values. Each group applies every filter but its own. The gender and kids section
  -- lists are one filter, so neither of those two groups applies it.
  select case v.kind when 'kids' then 'kids_section' when 'range' then 'size_range' else v.kind end,
    substr(v.x, length(v.kind) + 2), count(*)
    from flags f
    cross join lateral (select x, split_part(x, ':', 1) as kind from unnest(f.facets) x) v
    where f.ok_store and f.ok_price and f.ok_sale
      and (v.kind in ('gender', 'kids') or f.ok_gender)
      and (v.kind = 'category' or f.ok_category)
      and (v.kind = 'colour' or f.ok_colour)
      and (v.kind = 'range' or f.ok_range)
      and (v.kind = 'size' or f.ok_size)
      -- "size:known" and "size:known:<system>" are markers, not sizes.
      and (v.kind <> 'size' or split_part(v.x, ':', 2) <> 'known')
    group by v.kind, v.x
  union all
  select 'on_sale', 'true', count(*)
    from flags f
    where f.on_sale and f.ok_store and f.ok_gender and f.ok_category and f.ok_colour and f.ok_price
      and f.ok_range and f.ok_size
    having count(*) > 0
  order by 1, 3 desc, 2;
end;
$func$;

notify pgrst, 'reload schema';
