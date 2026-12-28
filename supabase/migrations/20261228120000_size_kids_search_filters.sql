-- Size, size range, kids section and gender list filters for search_catalog, search_catalog_facets and
-- shuffled_products_by_store, in two modes (match_mode): 'only' and 'prefer'. See supabase/README.md.
--
-- products.facets gets range:*, kids:* and size:* values. The three functions are dropped and made again
-- with more arguments (all with defaults), so a call with the old arguments still works.
-- Do not deploy during a scrape. Rollback: supabase/rollbacks/20261228120000_size_kids_search_filters.down.sql
--
-- Dry run (read only): products, rows that the backfill writes, and why.
-- dry-run:start
-- select count(*) as products,
--   count(*) filter (where cardinality(size_ranges) > 0 or jsonb_array_length(sizes) > 0 or exists (
--     select 1 from public.product_tags pt join public.tags t on t.id = pt.tag_id
--     where pt.product_id = p.id and t.name in ('Girls', 'Boys', 'Toddler', 'Baby'))) as rows_to_write,
--   count(*) filter (where cardinality(size_ranges) > 0) as with_range,
--   count(*) filter (where jsonb_array_length(sizes) > 0) as with_sizes
-- from public.products p;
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
    || array(
      -- Kids sections come from the store's tags only.
      select 'kids:' || lower(t.name)
      from public.product_tags pt join public.tags t on t.id = pt.tag_id
      where pt.product_id = p.id and t.name in ('Girls', 'Boys', 'Toddler', 'Baby')
      order by 1
    )
    || array(select 'range:' || r from unnest(p.size_ranges) r)
    -- Only sizes that are in stock or not known. A label that was not understood gives nothing.
    || array(
      select distinct 'size:' || lower(z ->> 'system') || ':' || lower(z ->> 'value')
      from jsonb_array_elements(p.sizes) z
      where z ->> 'system' is not null and z ->> 'value' is not null and (z ->> 'in_stock') is distinct from 'false'
      order by 1
    )
    -- "The store gave sizes", also when all are sold out: in general and for each size system.
    || array(
      select distinct k.v
      from jsonb_array_elements(p.sizes) z
      cross join lateral (values ('size:known'), ('size:known:' || lower(z ->> 'system'))) k (v)
      where z ->> 'system' is not null and z ->> 'value' is not null
      order by 1
    )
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
  before insert or update of item_name, item_descriptions, description, brand, store, color_name, material, size_ranges, sizes
  on public.products
  for each row execute function public.products_refresh_search();

-- The list filters of the search and feed functions, read once per call. A list that is null or empty is off.
do $$
begin
  if to_regtype('public.catalog_filter') is null then
    create type public.catalog_filter as (
      who text[],          -- 'gender:...' and 'kids:...' values; null = off
      asks_kids boolean,   -- a kids section was asked for
      ranges text[],       -- 'range:...' values; null = off
      sized boolean,       -- a size was asked for
      -- Wanted 'size:...' values for each section ("anyone": a size with no section) ...
      s_anyone text[], s_womens text[], s_mens text[], s_kids text[],
      s_girls text[], s_boys text[], s_toddler text[], s_baby text[],
      -- ... and the 'size:known:<system>' values that show a product has data to compare with them.
      k_anyone text[], k_womens text[], k_mens text[], k_kids text[],
      k_girls text[], k_boys text[], k_toddler text[], k_baby text[]
    );
  end if;
end $$;

create or replace function public.catalog_filter(genders text[], kids_sections text[], size_ranges text[], sizes jsonb)
returns public.catalog_filter
language plpgsql
immutable
set search_path = public, pg_catalog
as $filter$
declare
  f public.catalog_filter;
  bad text;
  pairs jsonb := case when jsonb_typeof(sizes) = 'array' then sizes else '[]'::jsonb end;
begin
  if sizes is not null and jsonb_typeof(sizes) not in ('array', 'null') then
    raise exception 'sizes must be a list of {"section", "sizes"}' using errcode = '22023';
  end if;
  -- At most 50 entries of each list. A pair with an unknown section is an error: without it, the call
  -- would show products in every size.
  select p.pair ->> 'section' into bad
    from (select e.pair from jsonb_array_elements(pairs) e (pair) limit 50) p
    where lower(p.pair ->> 'section') not in ('womens', 'mens', 'kids', 'girls', 'boys', 'toddler', 'baby')
    limit 1;
  if bad is not null then
    raise exception 'unknown section in sizes: %', left(bad, 20) using errcode = '22023';
  end if;

  select array_agg(v) into f.who from (
    (select 'gender:' || lower(g) as v from unnest(genders) g limit 50)
    union all
    (select 'kids:' || lower(k) from unnest(kids_sections) k limit 50)
  ) w;
  f.asks_kids := coalesce(cardinality(kids_sections) > 0, false);
  select array_agg('range:' || lower(r.v)) into f.ranges from (select u as v from unnest(size_ranges) u limit 50) r;

  with wanted as (
    select coalesce(lower(p.pair ->> 'section'), 'anyone') as section, lower(z.size) as size
    from (select e.pair from jsonb_array_elements(pairs) e (pair) limit 50) p
    cross join lateral (
      select s.size from jsonb_array_elements_text(
        case when jsonb_typeof(p.pair -> 'sizes') = 'array' then p.pair -> 'sizes' else '[]'::jsonb end
      ) s (size) limit 50
    ) z
  ), by_section as (
    select section,
      array_agg('size:' || size) as s,
      array_agg('size:known:' || split_part(size, ':', 1)) as k
    from wanted group by section
  )
  select
    count(*) > 0,
    coalesce(max(s) filter (where section = 'anyone'), '{}'), coalesce(max(s) filter (where section = 'womens'), '{}'),
    coalesce(max(s) filter (where section = 'mens'), '{}'), coalesce(max(s) filter (where section = 'kids'), '{}'),
    coalesce(max(s) filter (where section = 'girls'), '{}'), coalesce(max(s) filter (where section = 'boys'), '{}'),
    coalesce(max(s) filter (where section = 'toddler'), '{}'), coalesce(max(s) filter (where section = 'baby'), '{}'),
    coalesce(max(k) filter (where section = 'anyone'), '{}'), coalesce(max(k) filter (where section = 'womens'), '{}'),
    coalesce(max(k) filter (where section = 'mens'), '{}'), coalesce(max(k) filter (where section = 'kids'), '{}'),
    coalesce(max(k) filter (where section = 'girls'), '{}'), coalesce(max(k) filter (where section = 'boys'), '{}'),
    coalesce(max(k) filter (where section = 'toddler'), '{}'), coalesce(max(k) filter (where section = 'baby'), '{}')
  into
    f.sized,
    f.s_anyone, f.s_womens, f.s_mens, f.s_kids, f.s_girls, f.s_boys, f.s_toddler, f.s_baby,
    f.k_anyone, f.k_womens, f.k_mens, f.k_kids, f.k_girls, f.k_boys, f.k_toddler, f.k_baby
  from by_section;
  return f;
end;
$filter$;

-- How well one product (its facets) passes each filter: 0 known to match (or filter off), 1 no data,
-- 2 known not to match. They have no "set search_path" so that Postgres can inline them into the queries.
create or replace function public.catalog_who_level(facets text[], f public.catalog_filter)
returns int
language sql
immutable
as $lvl$
  select case
    when (f).who is null or facets && (f).who then 0
    when not facets && array['gender:womens', 'gender:mens', 'gender:kids', 'gender:unisex'] then 1
    -- A kids product with no section may be in the section that was asked for.
    when (f).asks_kids and 'gender:kids' = any (facets)
      and not facets && array['kids:girls', 'kids:boys', 'kids:toddler', 'kids:baby'] then 1
    else 2
  end
$lvl$;

create or replace function public.catalog_range_level(facets text[], f public.catalog_filter)
returns int
language sql
immutable
as $lvl$
  select case
    when (f).ranges is null or facets && (f).ranges then 0
    when not facets && array['range:standard', 'range:plus', 'range:petite', 'range:tall', 'range:big-tall', 'range:maternity'] then 1
    else 2
  end
$lvl$;

-- A size counts only for a product of its section. "No data" means: no section that was asked for, or no
-- size in a system that was asked for (a bag, or a shoe when only clothing sizes were given).
create or replace function public.catalog_size_level(facets text[], f public.catalog_filter)
returns int
language sql
immutable
as $lvl$
  select case
    when (f).sized is not true then 0
    when facets && (f).s_anyone
      or ('gender:womens' = any (facets) and facets && (f).s_womens)
      or ('gender:mens' = any (facets) and facets && (f).s_mens)
      or ('gender:kids' = any (facets) and facets && (f).s_kids)
      or ('kids:girls' = any (facets) and facets && (f).s_girls)
      or ('kids:boys' = any (facets) and facets && (f).s_boys)
      or ('kids:toddler' = any (facets) and facets && (f).s_toddler)
      or ('kids:baby' = any (facets) and facets && (f).s_baby) then 0
    when facets && (f).k_anyone
      or ('gender:womens' = any (facets) and facets && (f).k_womens)
      or ('gender:mens' = any (facets) and facets && (f).k_mens)
      or ('gender:kids' = any (facets) and facets && (f).k_kids)
      or ('kids:girls' = any (facets) and facets && (f).k_girls)
      or ('kids:boys' = any (facets) and facets && (f).k_boys)
      or ('kids:toddler' = any (facets) and facets && (f).k_toddler)
      or ('kids:baby' = any (facets) and facets && (f).k_baby) then 2
    else 1
  end
$lvl$;

create or replace function public.catalog_match_level(facets text[], f public.catalog_filter)
returns int
language sql
immutable
as $lvl$
  select greatest(public.catalog_who_level(facets, f), public.catalog_range_level(facets, f), public.catalog_size_level(facets, f))
$lvl$;

revoke all on function public.catalog_filter(text[], text[], text[], jsonb) from public, anon;
grant execute on function public.catalog_filter(text[], text[], text[], jsonb) to authenticated, service_role;
revoke all on function public.catalog_who_level(text[], public.catalog_filter) from public, anon;
grant execute on function public.catalog_who_level(text[], public.catalog_filter) to authenticated, service_role;
revoke all on function public.catalog_range_level(text[], public.catalog_filter) from public, anon;
grant execute on function public.catalog_range_level(text[], public.catalog_filter) to authenticated, service_role;
revoke all on function public.catalog_size_level(text[], public.catalog_filter) from public, anon;
grant execute on function public.catalog_size_level(text[], public.catalog_filter) to authenticated, service_role;
revoke all on function public.catalog_match_level(text[], public.catalog_filter) from public, anon;
grant execute on function public.catalog_match_level(text[], public.catalog_filter) to authenticated, service_role;

drop function if exists public.search_catalog(text, text[], text, text, text[], numeric, numeric, boolean, int, real, bigint);
drop function if exists public.search_catalog_facets(text, text[], text, text, text[], numeric, numeric, boolean);
drop function if exists public.shuffled_products_by_store(bigint, text[], text, text, text[], numeric, numeric, boolean, int, jsonb, int);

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
    -- One read of idx_products_listing for all the stores. Every matching row is needed, because the order
    -- comes from the seed.
    select c.store as name, c.id,
      case when recent_pool is null then 0
        else row_number() over (partition by c.store order by c.id desc) end as age,
      case when listed then public.catalog_match_level(c.facets, flt) else 0 end as lvl
    from public.products c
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
  join public.products p on p.id = g.id
  where g.n <= lim
  order by g.name, g.n;
end;
$func$;

revoke all on function public.search_catalog(text, text[], text, text, text[], numeric, numeric, boolean, int, real, bigint, text[], text[], text[], jsonb, text, int) from public, anon;
grant execute on function public.search_catalog(text, text[], text, text, text[], numeric, numeric, boolean, int, real, bigint, text[], text[], text[], jsonb, text, int) to authenticated;
revoke all on function public.search_catalog_facets(text, text[], text, text, text[], numeric, numeric, boolean, text[], text[], text[], jsonb, text) from public, anon;
grant execute on function public.search_catalog_facets(text, text[], text, text, text[], numeric, numeric, boolean, text[], text[], text[], jsonb, text) to authenticated;
revoke all on function public.shuffled_products_by_store(bigint, text[], text, text, text[], numeric, numeric, boolean, int, jsonb, int, text[], text[], text[], jsonb, text) from public, anon, service_role;
grant execute on function public.shuffled_products_by_store(bigint, text[], text, text, text[], numeric, numeric, boolean, int, jsonb, int, text[], text[], text[], jsonb, text) to authenticated;

-- Only rows whose values change are written, and updated_at does not move.
alter table public.products disable trigger trg_products_set_updated_at;
update public.products p
  set facets = public.product_search_facets(p)
  where p.facets is distinct from public.product_search_facets(p);
alter table public.products enable trigger trg_products_set_updated_at;
