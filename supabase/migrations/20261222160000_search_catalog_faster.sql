-- Stop search_catalog and search_catalog_facets from reaching the statement timeout. Both read almost the whole
-- products table (with its raw payload) on each call, which is slow on a small instance when the pages are not
-- in memory. Now an empty search reads only an index, a page of results is chosen before its rows are read,
-- catalog_cutoff() runs once per call, and the facet counts stay in memory. Results do not change.
-- The two indexes lock writes on products while they build (a few seconds): do not deploy during a scrape.
-- Run "vacuum (analyze) public.products;" after the deploy, in its own statement.
-- Rollback: supabase/rollbacks/20261222160000_search_catalog_faster.down.sql

-- Holds every column that an empty search filters on, so it does not read the wide table rows.
create index if not exists idx_products_listing
  on public.products (id) include (last_seen_at, store, facets, price_amount, on_sale);

-- Newest first, for the app query on products_with_tags.
create index if not exists idx_products_created_at on public.products (created_at desc, id desc);

-- Nearly every row passes the age limit, so this index made the planner read the table in random order.
drop index if exists public.idx_products_last_seen_at;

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
  cursor_id bigint default null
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
  rank real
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
  facet_gender text[] := case when gender is null then null else array['gender:' || gender] end;
  facet_category text[] := case when category is null then null else array['category:' || category] end;
  facet_colours text[] := (select array_agg('colour:' || c) from unnest(colours) c);
begin
  if tsq is not null and cleaned <> '' then
    -- Plain count (no LIMIT): with a LIMIT the planner prefers a table scan when matches are rare.
    select count(*) into fts_count from (
      select 1 from public.products p
      where p.last_seen_at >= cutoff
        and p.search_doc @@ tsq
        and (stores is null or p.store = any (stores))
        and (facet_gender is null or p.facets @> facet_gender)
        and (facet_category is null or p.facets @> facet_category)
        and (facet_colours is null or p.facets && facet_colours)
        and (price_min is null or p.price_amount >= price_min)
        and (price_max is null or p.price_amount <= price_max)
        and (not coalesce(only_on_sale, false) or p.on_sale)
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
    m.score
  from (
    -- Pick the ids of the page first, then read only those rows from the table.
    -- Empty query: idx_products_listing has every column used here, so the table is not read.
    (
      select c.id, 0::real as score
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
        and (cursor_rank is null or (0::real, c.id) < (cursor_rank, cursor_id))
      order by c.id desc
      limit lim
    )
    union all
    (
      select s.id, s.score
      from (
        select
          c.id,
          (case
             when tsq is not null and c.search_doc @@ tsq then 1 + ts_rank_cd(c.search_doc, tsq, 1)
             when tsq is not null then word_similarity(cleaned, c.item_name)
             else 0
           end)::real as score
        from public.products c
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
      where cursor_rank is null or (s.score, s.id) < (cursor_rank, cursor_id)
      order by s.score desc, s.id desc
      limit lim
    )
  ) m
  join public.products p on p.id = m.id
  order by m.score desc, m.id desc;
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
  only_on_sale boolean default null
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
begin
  if tsq is not null and cleaned <> '' then
    select count(*) into fts_count from (
      select 1 from public.products p where p.last_seen_at >= cutoff and p.search_doc @@ tsq
    ) few;
    use_typo := fts_count < 5 and cleaned !~ '["-]' and cleaned !~ '\mor\M';  -- no typo guess for operator queries
  end if;

  return query
  with hits as (
    select p.store, p.facets, p.price_amount, p.on_sale
    from public.products p
    where cleaned = '' and p.last_seen_at >= cutoff
    union all
    select p.store, p.facets, p.price_amount, p.on_sale
    from public.products p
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
      (gender is null or h.facets @> array['gender:' || gender]) as ok_gender,
      (category is null or h.facets @> array['category:' || category]) as ok_category,
      (colours is null or h.facets && (select array_agg('colour:' || c) from unnest(colours) c)) as ok_colour,
      ((price_min is null or h.price_amount >= price_min) and (price_max is null or h.price_amount <= price_max)) as ok_price,
      (not coalesce(only_on_sale, false) or h.on_sale) as ok_sale
    from hits h
  )
  select 'store'::text, f.store, count(*)
    from flags f where f.ok_gender and f.ok_category and f.ok_colour and f.ok_price and f.ok_sale group by f.store
  union all
  select 'gender', substr(x, 8), count(*)
    from flags f, unnest(f.facets) x
    where x like 'gender:%' and f.ok_store and f.ok_category and f.ok_colour and f.ok_price and f.ok_sale group by x
  union all
  select 'category', substr(x, 10), count(*)
    from flags f, unnest(f.facets) x
    where x like 'category:%' and f.ok_store and f.ok_gender and f.ok_colour and f.ok_price and f.ok_sale group by x
  union all
  select 'colour', substr(x, 8), count(*)
    from flags f, unnest(f.facets) x
    where x like 'colour:%' and f.ok_store and f.ok_gender and f.ok_category and f.ok_price and f.ok_sale group by x
  union all
  select 'on_sale', 'true', count(*)
    from flags f where f.on_sale and f.ok_store and f.ok_gender and f.ok_category and f.ok_colour and f.ok_price
    having count(*) > 0
  order by 1, 3 desc, 2;
end;
$func$;
