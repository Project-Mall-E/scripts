-- shuffled_products_by_store (the Home feed) was slow mostly because it read all of products: the planner
-- expected tens of thousands of page rows and joined them with a sequential scan. It now reads products by
-- primary key, only for the rows that it returns. It picks those rows from the narrow table product_search,
-- so a scrape (which makes the index-only read of products fetch table rows) does not slow it down.
-- Same rows in the same order. create or replace keeps the grants (authenticated and anon).
-- Needs 20270101160000_search_narrow_table.sql. Safe to run twice. Do not deploy during a scrape.
-- Check: supabase/tests/feed_from_search_copy.sh
-- Rollback: supabase/rollbacks/20270101200000_feed_from_search_copy.down.sql. Run it before the rollback of
-- the narrow table: without product_search the feed fails.

-- For a call for one store or a few stores, as for the later pages of the feed.
create index if not exists idx_product_search_store on public.product_search (store);

create or replace function public.shuffled_products_by_store(
  seed bigint,
  stores text[] default null,
  gender text default null,
  category text default null,
  colours text[] default null,
  price_min numeric default null,
  price_max numeric default null,
  only_on_sale boolean default null,
  page_size int default 20,
  cursors jsonb default null,
  recent_pool int default null,
  genders text[] default null,
  kids_sections text[] default null,
  size_ranges text[] default null,
  sizes jsonb default null,
  match_mode text default 'only'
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
  pool_floor bigint,
  match_level int
)
language plpgsql
stable
security invoker
set search_path = public, extensions, pg_catalog
set plan_cache_mode = force_custom_plan
-- The sorts of a call for all stores hold every matching product. With the small default they go to disk.
-- 8 MB is enough for 63,000 products; the server has little memory.
set work_mem = '8MB'
as $func$
declare
  lim int := greatest(1, least(coalesce(page_size, 20), 100));
  -- Read once: catalog_cutoff() is not inlined, so calling it for every row is slow.
  cutoff timestamptz := public.catalog_cutoff();
  wanted text[];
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
  if prefer and exists (select 1 from jsonb_each(cursors) e where e.value ->> 'match' is null) then
    raise exception 'each cursor needs "match" (match_level of the last row) with match_mode prefer' using errcode = '22023';
  end if;
  -- At most 50 stores and 50 colours, as in search_catalog. unnest also flattens a nested array.
  wanted := case
    when stores is null then array(select st.name from public.stores st order by st.name limit 50)
    else array(select distinct f.s from (select s from unnest(stores) s limit 50) f)
  end;
  colours := case when colours is not null then array(select c from unnest(colours) c limit 50) end;
  facet_colours := (select array_agg('colour:' || c) from unnest(colours) c);

  return query
  with matching as (
    -- The narrow copy of the products. Every matching row is needed, because the order comes from the seed,
    -- and this read does not depend on vacuum. A read of products does: right after a scrape it fetches
    -- the wide table rows.
    select c.store as name, c.id,
      case when recent_pool is null then 0
        else row_number() over (partition by c.store order by c.id desc) end as age,
      -- With "only", each row that passes the filter below has level 0.
      case when prefer then public.catalog_match_level(c.facets, flt) else 0 end as lvl
    from public.product_search c
    where c.store = any(wanted)
      and c.last_seen_at >= cutoff
      and (facet_gender is null or c.facets @> facet_gender)
      and (facet_category is null or c.facets @> facet_category)
      and (facet_colours is null or c.facets && facet_colours)
      and (price_min is null or c.price_amount >= price_min)
      and (price_max is null or c.price_amount <= price_max)
      and (not coalesce(only_on_sale, false) or c.on_sale)
      and (not listed or public.catalog_match_level(c.facets, flt) <= case when prefer then 1 else 0 end)
  ),
  pooled as (
    -- floor_id: with recent_pool, the lowest id of the store's newest matching products. The cursor keeps it,
    -- so a product does not move in or out of the pool between pages when a scrape adds rows.
    select m.name, m.id, m.lvl,
      case when recent_pool is null then 0 else coalesce(
        (cursors -> m.name ->> 'floor')::bigint,
        min(m.id) filter (where m.age = greatest(recent_pool, 1)) over (partition by m.name),
        0) end as floor_id,
      (cursors -> m.name ->> 'id')::bigint as last_id,
      coalesce((cursors -> m.name ->> 'match')::int, 0) as last_lvl
    from matching m
  ),
  page as (
    -- Known matches first, then ("prefer") products with no data. In each: the pool first, then older
    -- products, each in the order that the seed gives.
    select k.name, k.id, k.floor_id, k.lvl,
      row_number() over (partition by k.name order by 2 * k.lvl + (k.id < k.floor_id)::int, hashint8extended(k.id, seed), k.id) as n
    from pooled k
    where k.last_id is null
      or (2 * k.lvl + (k.id < k.floor_id)::int, hashint8extended(k.id, seed), k.id)
        > (2 * k.last_lvl + (k.last_id < k.floor_id)::int, hashint8extended(k.last_id, seed), k.last_id)
  )
  select
    p.id, p.store, p.item_name, p.item_image_link, p.item_image_links, p.item_link, p.price_text,
    p.price_amount, p.original_price_amount, p.on_sale, p.item_descriptions,
    coalesce((
      select jsonb_agg(jsonb_build_object('id', t.id, 'name', t.name) order by t.name)
      from public.product_tags pt join public.tags t on t.id = pt.tag_id where pt.product_id = p.id
    ), '[]'::jsonb),
    p.style_group_id,
    coalesce(p.color_name, (select e.tags ->> 'colour_family' from public.product_enrichment e where e.product_id = p.id)),
    0::real,
    g.floor_id,
    g.lvl
  from page g
  -- One lookup by primary key for each row of the page. The planner cannot know how few rows pass n <= lim,
  -- and with a plain join it reads all of products. "offset 0" keeps it from making that join again.
  cross join lateral (
    select r.id, r.store, r.item_name, r.item_image_link, r.item_image_links, r.item_link, r.price_text,
      r.price_amount, r.original_price_amount, r.on_sale, r.item_descriptions, r.style_group_id, r.color_name
    from public.products r
    where r.id = g.id
    offset 0
  ) p
  where g.n <= lim
  order by g.name, g.n;
end;
$func$;

notify pgrst, 'reload schema';
