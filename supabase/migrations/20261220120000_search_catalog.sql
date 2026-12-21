-- Ranked, filterable search: search_catalog (page of results) and search_catalog_facets (counts for filter chips).
-- search_products stays until the app has moved over; drop it in a later migration.
--
-- products.search_doc is a weighted tsvector. It is a normal column kept up to date by triggers, because the
-- LLM tags live in product_enrichment and a generated column cannot read another table.
--   A: name, category, subcategory    B: colours, material, pattern, fit, sleeve, neckline, occasion, season, search terms
--   C: description                    D: store, brand
-- products.facets holds filter values as 'gender:womens', 'category:tops', 'colour:red' (GIN indexed).

create extension if not exists pg_trgm;

alter table public.products add column if not exists search_doc tsvector;
alter table public.products add column if not exists facets text[] not null default array[]::text[];
alter table public.products add column if not exists on_sale boolean
  generated always as (
    original_price_amount is not null and price_amount is not null and original_price_amount > price_amount
  ) stored;

create index if not exists idx_products_search_doc on public.products using gin (search_doc);
create index if not exists idx_products_facets on public.products using gin (facets);
create index if not exists idx_products_price_amount on public.products (price_amount);
-- idx_products_item_name_trgm (pg_trgm GIN on item_name) already exists.

create or replace function public.product_search_doc(p public.products)
returns tsvector
language sql
stable
set search_path = public, pg_catalog
as $f$
  select
    setweight(to_tsvector('english', coalesce(p.item_name, '') || ' ' || coalesce(e.tags ->> 'category', '') || ' '
                                     || coalesce(e.tags ->> 'subcategory', '')), 'A')
    || setweight(to_tsvector('english',
         coalesce(e.tags ->> 'colour_family', '') || ' ' || coalesce(p.color_name, '') || ' '
         || coalesce(p.material, e.tags ->> 'material', '') || ' ' || coalesce(e.tags ->> 'pattern', '') || ' '
         || coalesce(e.tags ->> 'fit', '') || ' ' || coalesce(e.tags ->> 'sleeve', '') || ' '
         || coalesce(e.tags ->> 'neckline', '') || ' '
         || coalesce((select string_agg(x, ' ') from jsonb_array_elements_text(
              case when jsonb_typeof(e.tags -> 'occasion') = 'array' then e.tags -> 'occasion' else '[]'::jsonb end) x), '') || ' '
         || coalesce((select string_agg(x, ' ') from jsonb_array_elements_text(
              case when jsonb_typeof(e.tags -> 'season') = 'array' then e.tags -> 'season' else '[]'::jsonb end) x), '') || ' '
         || coalesce(array_to_string(e.search_terms, ' '), '')), 'B')
    || setweight(to_tsvector('english', coalesce(p.description, '') || ' '
                                        || coalesce(array_to_string(p.item_descriptions, ' '), '')), 'C')
    || setweight(to_tsvector('english', coalesce(p.store, '') || ' ' || coalesce(p.brand, '')), 'D')
  from (select 1) one
  left join public.product_enrichment e on e.product_id = p.id
$f$;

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

-- Products: rebuild on insert and when a searched column changes.
create or replace function public.products_refresh_search()
returns trigger
language plpgsql
set search_path = public, pg_catalog
as $f$
begin
  new.search_doc := public.product_search_doc(new);
  new.facets := public.product_search_facets(new);
  return new;
end;
$f$;

drop trigger if exists trg_products_refresh_search on public.products;
create trigger trg_products_refresh_search
  before insert or update of item_name, item_descriptions, description, brand, store, color_name, material
  on public.products
  for each row execute function public.products_refresh_search();

-- Enrichment: rebuild the product it belongs to. Setting only search_doc and facets does not fire the trigger above.
create or replace function public.product_enrichment_refresh_search()
returns trigger
language plpgsql
set search_path = public, pg_catalog
as $f$
begin
  update public.products p
    set search_doc = public.product_search_doc(p), facets = public.product_search_facets(p)
    where p.id = coalesce(new.product_id, old.product_id);
  return null;
end;
$f$;

drop trigger if exists trg_product_enrichment_refresh_search on public.product_enrichment;
create trigger trg_product_enrichment_refresh_search
  after insert or update or delete on public.product_enrichment
  for each row execute function public.product_enrichment_refresh_search();

-- Backfill without moving updated_at.
alter table public.products disable trigger trg_products_set_updated_at;
update public.products p
  set search_doc = public.product_search_doc(p), facets = public.product_search_facets(p);
alter table public.products enable trigger trg_products_set_updated_at;

-- Synonyms for gaps the LLM search_terms do not cover. Both sides are lower case.
create table if not exists public.search_synonyms (
  term text primary key check (term = lower(term)),
  expands_to text[] not null
);
alter table public.search_synonyms enable row level security;
revoke all on public.search_synonyms from public, anon;
grant select on public.search_synonyms to authenticated;
grant all on public.search_synonyms to service_role;
drop policy if exists search_synonyms_select_authenticated on public.search_synonyms;
create policy search_synonyms_select_authenticated on public.search_synonyms for select to authenticated using (true);

insert into public.search_synonyms (term, expands_to) values
  ('pants', array['trousers']),
  ('trousers', array['pants']),
  ('sneakers', array['trainers']),
  ('trainers', array['sneakers']),
  ('jumper', array['sweater', 'pullover']),
  ('sweater', array['jumper', 'pullover']),
  ('hoodie', array['hooded sweatshirt']),
  ('tee', array['t-shirt'])
on conflict (term) do nothing;

-- Query text to tsquery. Every word must match (AND); a word with synonyms matches any of them.
-- A query with a quote, a minus or the word "or" goes straight to websearch_to_tsquery (no synonyms).
create or replace function public.search_catalog_tsquery(q text)
returns tsquery
language plpgsql
stable
set search_path = public, pg_catalog
as $f$
declare
  cleaned text := trim(left(coalesce(q, ''), 200));
  result tsquery;
  word_q tsquery;
  tok text;
  syn text;
  n int := 0;
begin
  if cleaned = '' then
    return null;
  end if;
  if cleaned ~ '["-]' or cleaned ~* '\mor\M' then
    result := websearch_to_tsquery('english', cleaned);
  else
    foreach tok in array regexp_split_to_array(lower(cleaned), '\s+') loop
      n := n + 1;
      exit when n > 8;
      word_q := websearch_to_tsquery('english', tok);
      for syn in select unnest(expands_to) from public.search_synonyms where term = tok loop
        word_q := word_q || websearch_to_tsquery('english', syn);
      end loop;
      if numnode(word_q) = 0 then
        continue;  -- a stop word such as "the"
      end if;
      result := case when result is null then word_q else result && word_q end;
    end loop;
  end if;
  if result is null or numnode(result) = 0 then
    return null;
  end if;
  return result;
end;
$f$;

-- One page of results. Rank is 1 + ts_rank_cd for full-text matches and the trigram similarity (below 1) for typo
-- matches, so typo matches come after all full-text matches. Page with (cursor_rank, cursor_id) from the last row.
-- An empty query returns every product that passes the filters, newest id first (rank 0).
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
set search_path = public, extensions, pg_catalog  -- pg_trgm (word_similarity, <%) lives in extensions on hosted
as $func$
declare
  lim int := greatest(1, least(coalesce(page_size, 40), 100));
  tsq tsquery := public.search_catalog_tsquery(q);
  cleaned text := lower(trim(left(coalesce(q, ''), 200)));
  use_typo boolean := false;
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
      where p.search_doc @@ tsq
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
    select
      c.id,
      (case
         when tsq is not null and c.search_doc @@ tsq then 1 + ts_rank_cd(c.search_doc, tsq, 1)
         when tsq is not null then word_similarity(cleaned, c.item_name)
         else 0
       end)::real as score
    from public.products c
    where (
        tsq is null and cleaned = ''
        or (tsq is not null and c.search_doc @@ tsq)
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
  ) m
  join public.products p on p.id = m.id
  where cursor_rank is null or (m.score, m.id) < (cursor_rank, cursor_id)
  order by m.score desc, m.id desc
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
  only_on_sale boolean default null
)
returns table (facet text, value text, n bigint)
language plpgsql
stable
security invoker
set search_path = public, extensions, pg_catalog  -- pg_trgm (word_similarity, <%) lives in extensions on hosted
as $func$
declare
  tsq tsquery := public.search_catalog_tsquery(q);
  cleaned text := lower(trim(left(coalesce(q, ''), 200)));
  use_typo boolean := false;
  -- Query words that are not stop words. A typo match must still account for every one of them.
  toks text[] := (select coalesce(array_agg(t), '{}') from unnest(regexp_split_to_array(lower(trim(left(coalesce(q, ''), 200))), '\s+')) t
                  where numnode(websearch_to_tsquery('english', t)) > 0);
  fts_count int;
begin
  if tsq is not null and cleaned <> '' then
    select count(*) into fts_count from (select 1 from public.products p where p.search_doc @@ tsq) few;
    use_typo := fts_count < 5 and cleaned !~ '["-]' and cleaned !~ '\mor\M';  -- no typo guess for operator queries
  end if;

  return query
  with hits as (
    select p.store, p.facets, p.price_amount, p.on_sale
    from public.products p
    where tsq is null and cleaned = ''
       or (tsq is not null and p.search_doc @@ tsq)
       or (use_typo and cleaned <% p.item_name and not exists (
             select 1 from unnest(toks) w
             where not (p.search_doc @@ websearch_to_tsquery('english', w) or w <% p.item_name)))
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

revoke execute on function public.search_catalog(text, text[], text, text, text[], numeric, numeric, boolean, int, real, bigint) from public, anon;
revoke execute on function public.search_catalog_facets(text, text[], text, text, text[], numeric, numeric, boolean) from public, anon;
grant execute on function public.search_catalog(text, text[], text, text, text[], numeric, numeric, boolean, int, real, bigint) to authenticated;
grant execute on function public.search_catalog_facets(text, text[], text, text, text[], numeric, numeric, boolean) to authenticated;
