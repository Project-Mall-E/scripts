-- The gender filter uses the store's gender tags (Womens, Mens, Kids, Unisex). The local model's value is
-- used only for a product with no such tag. A unisex product also gets the women's and men's values.
--
-- The backfill writes only rows whose values change, in five statements, and does not move updated_at.
-- Do not deploy during a scrape.
-- Rollback: supabase/rollbacks/20261227170000_gender_facet_from_store_tags.down.sql
--
-- Dry run (read only). One row per store: products, with a gender value now, with one after the change,
-- and rows to write.
-- dry-run:start
-- with tagged as (
--   select pt.product_id, array_agg(lower(t.name)) as genders
--   from public.product_tags pt join public.tags t on t.id = pt.tag_id
--   where t.name in ('Womens', 'Mens', 'Kids', 'Unisex')
--   group by pt.product_id
-- ), next as (
--   select p.store, p.facets,
--     array(
--       select 'gender:' || g.name
--       from (values (1, 'womens'), (2, 'mens'), (3, 'kids'), (4, 'unisex')) as g (n, name)
--       where g.name = any (coalesce(s.genders, array[e.tags ->> 'gender']))
--         or (g.name in ('womens', 'mens') and 'unisex' = any (coalesce(s.genders, array[e.tags ->> 'gender'])))
--       order by g.n
--     ) || array(select f from unnest(p.facets) f where f not like 'gender:%') as after
--   from public.products p
--   left join public.product_enrichment e on e.product_id = p.id
--   left join tagged s on s.product_id = p.id
-- )
-- select store, count(*),
--   count(*) filter (where exists (select 1 from unnest(facets) f where f like 'gender:%')),
--   count(*) filter (where exists (select 1 from unnest(after) f where f like 'gender:%')),
--   count(*) filter (where facets is distinct from after)
-- from next group by store order by store;
-- dry-run:end

create or replace function public.product_search_facets(p public.products)
returns text[]
language sql
stable
set search_path = public, pg_catalog
as $f$
  select array(
      -- A unisex product is also a women's and a men's product.
      select 'gender:' || g.name
      from (values (1, 'womens'), (2, 'mens'), (3, 'kids'), (4, 'unisex')) as g (n, name)
      where g.name = any (s.genders) or (g.name in ('womens', 'mens') and 'unisex' = any (s.genders))
      order by g.n
    )
    || array_remove(array[
      case when e.tags ->> 'category' is not null then 'category:' || (e.tags ->> 'category') end,
      case when e.tags ->> 'colour_family' is not null then 'colour:' || (e.tags ->> 'colour_family') end
    ], null)
  from (select 1) one
  left join public.product_enrichment e on e.product_id = p.id
  cross join lateral (
    -- The store's gender tags win. The model's value is used only when the store gives none.
    select coalesce(
      nullif(array(
        select lower(t.name)
        from public.product_tags pt join public.tags t on t.id = pt.tag_id
        where pt.product_id = p.id and t.name in ('Womens', 'Mens', 'Kids', 'Unisex')
      ), array[]::text[]),
      array[e.tags ->> 'gender']
    ) as genders
  ) s
$f$;

create or replace function public.sync_product_tags(p_product_id bigint)
returns void
language plpgsql
security definer
set search_path = public, pg_temp
as $sync$
declare
  v_tags text[];
begin
  select coalesce(array_agg(distinct s.tag), array[]::text[])
  into v_tags
  from public.product_categories pc
  cross join lateral unnest(pc.site_tags) as s (tag)
  where pc.product_id = p_product_id
    and pc.last_seen >= (select max(m.last_seen) from public.product_categories m where m.product_id = p_product_id)
      - make_interval(days => public.catalog_stale_days());

  if cardinality(v_tags) > 0 then
    insert into public.tags (name)
    select t from unnest(v_tags) t
    where not exists (select 1 from public.tags x where x.name = t)
    on conflict (name) do nothing;

    delete from public.product_tags pt
    using public.tags t
    where pt.product_id = p_product_id and t.id = pt.tag_id and t.name <> all (v_tags);

    insert into public.product_tags (product_id, tag_id)
    select p_product_id, t.id from public.tags t where t.name = any (v_tags)
    on conflict (product_id, tag_id) do nothing;
  end if;

  -- The gender filter values come from the tags. Write the row only when they change.
  update public.products p
    set facets = public.product_search_facets(p)
    where p.id = p_product_id and p.facets is distinct from public.product_search_facets(p);
end;
$sync$;

alter table public.products disable trigger trg_products_set_updated_at;

update public.products p
  set facets = public.product_search_facets(p)
  where p.id % 5 = 0 and p.facets is distinct from public.product_search_facets(p);

update public.products p
  set facets = public.product_search_facets(p)
  where p.id % 5 = 1 and p.facets is distinct from public.product_search_facets(p);

update public.products p
  set facets = public.product_search_facets(p)
  where p.id % 5 = 2 and p.facets is distinct from public.product_search_facets(p);

update public.products p
  set facets = public.product_search_facets(p)
  where p.id % 5 = 3 and p.facets is distinct from public.product_search_facets(p);

update public.products p
  set facets = public.product_search_facets(p)
  where p.id % 5 = 4 and p.facets is distinct from public.product_search_facets(p);

alter table public.products enable trigger trg_products_set_updated_at;
