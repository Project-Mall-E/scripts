-- Rollback of 20261228120000_size_kids_search_filters: the functions, facet values and trigger of before. Do not run during a scrape.

drop function if exists public.search_catalog(text, text[], text, text, text[], numeric, numeric, boolean, int, real, bigint, text[], text[], text[], jsonb, text, int);
drop function if exists public.search_catalog_facets(text, text[], text, text, text[], numeric, numeric, boolean, text[], text[], text[], jsonb, text);
drop function if exists public.shuffled_products_by_store(bigint, text[], text, text, text[], numeric, numeric, boolean, int, jsonb, int, text[], text[], text[], jsonb, text);

drop function if exists public.catalog_match_level(text[], public.catalog_filter);
drop function if exists public.catalog_size_level(text[], public.catalog_filter);
drop function if exists public.catalog_range_level(text[], public.catalog_filter);
drop function if exists public.catalog_who_level(text[], public.catalog_filter);
drop function if exists public.catalog_filter(text[], text[], text[], jsonb);
drop type if exists public.catalog_filter;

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

drop trigger if exists trg_products_refresh_search on public.products;
create trigger trg_products_refresh_search
  before insert or update of item_name, item_descriptions, description, brand, store, color_name, material
  on public.products
  for each row execute function public.products_refresh_search();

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
  facet_colours text[];
begin
  -- Bound the filter lists: they are checked against every row. unnest also flattens a nested array.
  stores := case when stores is not null then array(select s from unnest(stores) s limit 50) end;
  colours := case when colours is not null then array(select c from unnest(colours) c limit 50) end;
  facet_colours := (select array_agg('colour:' || c) from unnest(colours) c);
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
  -- Bound the filter lists: they are checked against every row. unnest also flattens a nested array.
  stores := case when stores is not null then array(select s from unnest(stores) s limit 50) end;
  colours := case when colours is not null then array(select c from unnest(colours) c limit 50) end;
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

revoke all on function public.search_catalog(text, text[], text, text, text[], numeric, numeric, boolean, int, real, bigint) from public, anon;
grant execute on function public.search_catalog(text, text[], text, text, text[], numeric, numeric, boolean, int, real, bigint) to authenticated;
revoke all on function public.search_catalog_facets(text, text[], text, text, text[], numeric, numeric, boolean) from public, anon;
grant execute on function public.search_catalog_facets(text, text[], text, text, text[], numeric, numeric, boolean) to authenticated;
revoke all on function public.shuffled_products_by_store(bigint, text[], text, text, text[], numeric, numeric, boolean, int, jsonb, int) from public, anon, service_role;
grant execute on function public.shuffled_products_by_store(bigint, text[], text, text, text[], numeric, numeric, boolean, int, jsonb, int) to authenticated;

-- Only rows whose values change are written, and updated_at does not move.
alter table public.products disable trigger trg_products_set_updated_at;
update public.products p
  set facets = public.product_search_facets(p)
  where p.facets is distinct from public.product_search_facets(p);
alter table public.products enable trigger trg_products_set_updated_at;
