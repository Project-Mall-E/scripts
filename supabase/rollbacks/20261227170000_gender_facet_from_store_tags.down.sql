-- Puts back the filter values that come from the local model only, and the earlier sync_product_tags.

create or replace function public.product_search_facets(p public.products)
returns text[]
language sql
stable
set search_path = public, pg_catalog
as $f$
  select array_remove(array[
    case when e.tags ->> 'gender' is not null then 'gender:' || (e.tags ->> 'gender') end,
    case when e.tags ->> 'category' is not null then 'category:' || (e.tags ->> 'category') end,
    case when e.tags ->> 'colour_family' is not null then 'colour:' || (e.tags ->> 'colour_family') end
  ], null)
  from (select 1) one
  left join public.product_enrichment e on e.product_id = p.id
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

  if cardinality(v_tags) = 0 then
    return;
  end if;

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
