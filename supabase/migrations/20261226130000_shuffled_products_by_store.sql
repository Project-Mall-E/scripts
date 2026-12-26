-- shuffled_products_by_store: like newest_products_by_store, but each store's products come in an order made
-- from `seed` and the product id, so a new seed shows different products. `recent_pool` first picks only from
-- the newest rows. newest_products_by_store stays for installed app versions.
-- Needs idx_products_listing (20261222160000_search_catalog_faster).
-- Rollback: supabase/rollbacks/20261226130000_shuffled_products_by_store.down.sql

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
  recent_pool int default null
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
  pool_floor bigint
)
language plpgsql
stable
security invoker
set search_path = public, extensions, pg_catalog
as $func$
declare
  lim int := greatest(1, least(coalesce(page_size, 20), 100));
  -- Read once: catalog_cutoff() is not inlined, so calling it for every row is slow.
  cutoff timestamptz := public.catalog_cutoff();
  wanted text[];
  facet_gender text[] := case when gender is null then null else array['gender:' || gender] end;
  facet_category text[] := case when category is null then null else array['category:' || category] end;
  facet_colours text[];
begin
  -- At most 50 stores and 50 colours, as in search_catalog. unnest also flattens a nested array.
  wanted := case
    when stores is null then array(select st.name from public.stores st order by st.name limit 50)
    else array(select distinct f.s from (select s from unnest(stores) s limit 50) f)
  end;
  colours := case when colours is not null then array(select c from unnest(colours) c limit 50) end;
  facet_colours := (select array_agg('colour:' || c) from unnest(colours) c);

  return query
  with matching as (
    -- One read of idx_products_listing for all the stores. Every matching row is needed, because the order
    -- comes from the seed.
    select c.store as name, c.id,
      case when recent_pool is null then 0
        else row_number() over (partition by c.store order by c.id desc) end as age
    from public.products c
    where c.store = any(wanted)
      and c.last_seen_at >= cutoff
      and (facet_gender is null or c.facets @> facet_gender)
      and (facet_category is null or c.facets @> facet_category)
      and (facet_colours is null or c.facets && facet_colours)
      and (price_min is null or c.price_amount >= price_min)
      and (price_max is null or c.price_amount <= price_max)
      and (not coalesce(only_on_sale, false) or c.on_sale)
  ),
  pooled as (
    -- floor_id: with recent_pool, the lowest id of the store's newest matching products. The cursor keeps it,
    -- so a product does not move in or out of the pool between pages when a scrape adds rows.
    select m.name, m.id,
      case when recent_pool is null then 0 else coalesce(
        (cursors -> m.name ->> 'floor')::bigint,
        min(m.id) filter (where m.age = greatest(recent_pool, 1)) over (partition by m.name),
        0) end as floor_id,
      (cursors -> m.name ->> 'id')::bigint as last_id
    from matching m
  ),
  page as (
    -- The pool first, then older products, each in the order that the seed gives.
    select k.name, k.id, k.floor_id,
      row_number() over (partition by k.name order by k.id < k.floor_id, hashint8extended(k.id, seed), k.id) as n
    from pooled k
    where k.last_id is null
      or (k.id < k.floor_id, hashint8extended(k.id, seed), k.id)
        > (k.last_id < k.floor_id, hashint8extended(k.last_id, seed), k.last_id)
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
    g.floor_id
  from page g
  join public.products p on p.id = g.id
  where g.n <= lim
  order by g.name, g.n;
end;
$func$;

revoke all on function public.shuffled_products_by_store(bigint, text[], text, text, text[], numeric, numeric, boolean, int, jsonb, int) from public, anon, service_role;
grant execute on function public.shuffled_products_by_store(bigint, text[], text, text, text[], numeric, numeric, boolean, int, jsonb, int) to authenticated;
