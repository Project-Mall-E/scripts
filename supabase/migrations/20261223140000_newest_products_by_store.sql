-- newest_products_by_store: the newest products of each store in one call, so the app does not send one
-- search_catalog request per store. Needs idx_products_listing (20261222160000_search_catalog_faster).
-- Rollback: supabase/rollbacks/20261223140000_newest_products_by_store.down.sql

create or replace function public.newest_products_by_store(
  stores text[] default null,
  gender text default null,
  category text default null,
  colours text[] default null,
  price_min numeric default null,
  price_max numeric default null,
  only_on_sale boolean default null,
  page_size int default 20,
  cursors jsonb default null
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
  lim int := greatest(1, least(coalesce(page_size, 20), 100));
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
  select
    p.id, p.store, p.item_name, p.item_image_link, p.item_image_links, p.item_link, p.price_text,
    p.price_amount, p.original_price_amount, p.on_sale, p.item_descriptions,
    coalesce((
      select jsonb_agg(jsonb_build_object('id', t.id, 'name', t.name) order by t.name)
      from public.product_tags pt join public.tags t on t.id = pt.tag_id where pt.product_id = p.id
    ), '[]'::jsonb),
    p.style_group_id,
    coalesce(p.color_name, (select e.tags ->> 'colour_family' from public.product_enrichment e where e.product_id = p.id)),
    0::real
  from unnest(wanted) w(name)
  cross join lateral (
    -- The empty-search branch of search_catalog for one store: idx_products_listing has every column used
    -- here. A store with no cursor starts at the newest id.
    select c.id
    from public.products c
    where c.store = w.name
      and c.id < coalesce((cursors ->> w.name)::bigint, 9223372036854775807)
      and c.last_seen_at >= cutoff
      and (facet_gender is null or c.facets @> facet_gender)
      and (facet_category is null or c.facets @> facet_category)
      and (facet_colours is null or c.facets && facet_colours)
      and (price_min is null or c.price_amount >= price_min)
      and (price_max is null or c.price_amount <= price_max)
      and (not coalesce(only_on_sale, false) or c.on_sale)
    order by c.id desc
    limit lim
  ) m
  join public.products p on p.id = m.id
  order by w.name, m.id desc;
end;
$func$;

revoke all on function public.newest_products_by_store(text[], text, text, text[], numeric, numeric, boolean, int, jsonb) from public, anon, service_role;
grant execute on function public.newest_products_by_store(text[], text, text, text[], numeric, numeric, boolean, int, jsonb) to authenticated;
