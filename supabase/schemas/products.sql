-- Combined declarative schema: normalized product catalog (tags normalized).
-- Place in supabase/schemas/ and use Supabase CLI to diff/generate migrations.
--
-- If `public.products` already existed without these columns, `CREATE TABLE IF NOT EXISTS`
-- skips DDL and migrations can fail on indexes; use migrations/20260319120100_repair_legacy_products_columns.sql.
--
-- Declarative apply order: users.sql → stores.sql → products.sql (upsert_product_from_json inserts into public.stores).

-- Extensions (trigram search on product names)
create extension if not exists pg_trgm;

-- Generated column expr must be immutable; core array_to_string / to_tsvector are stable.
-- plpgsql + immutable is accepted for the column; SQL-language functions would be auto-volatile.
create or replace function public.products_search_vector_from_row(
  item_name text,
  item_descriptions text[]
)
returns tsvector
language plpgsql
immutable
parallel safe
set search_path = public, pg_catalog
as $f$
begin
  return to_tsvector(
    'english'::regconfig,
    coalesce(item_name, '') || ' ' || coalesce(array_to_string(item_descriptions, ' '), '')
  );
end;
$f$;

-- 1) Tags
create table if not exists public.tags (
  id bigint generated always as identity primary key,
  name text not null unique,
  created_at timestamptz not null default now()
);

create index if not exists idx_tags_name on public.tags (lower(name));

-- 2) Products
create table if not exists public.products (
  id bigint generated always as identity primary key,
  store text not null,
  item_name text not null,
  item_image_link text,
  item_image_links text[] not null default array[]::text[],
  item_link text not null,
  price_text text,
  -- numeric parsed price (avoid column name "price": confuses some clients next to json key `price`)
  price_amount numeric(12, 2),
  -- list price when the item is on sale; null otherwise
  original_price_amount numeric(12, 2),
  currency text,
  item_descriptions text[] not null default array[]::text[],
  -- product page facts (scraping/pdp.py); null until a product page was read
  description text,
  brand text,
  sku text,
  color_name text,
  style_group_id text, -- shared by the colour variants of one style (scraper sets it)
  material text,
  list_price numeric(12, 2),
  sale_price numeric(12, 2),
  in_stock boolean,
  pdp_fetched_at timestamptz,
  size_ranges text[] not null default array[]::text[] -- pages, name and sizes (sync_product_size_ranges)
    constraint products_size_ranges_known
      check (size_ranges <@ array['standard', 'plus', 'petite', 'tall', 'big-tall', 'maternity']),
  sizes jsonb not null default '[]'::jsonb, -- {label, system, value, in_stock}
  size_ranges_from_sizes text[] not null default array[]::text[],
  last_seen_at timestamptz not null default now(), -- set by every upsert; the catalog hides rows not seen for catalog_stale_days()
  search_doc tsvector, -- weighted search document, kept by triggers (see the search_catalog section)
  facets text[] not null default array[]::text[], -- 'gender:womens', 'category:tops', 'colour:red'
  on_sale boolean generated always as (
    original_price_amount is not null and price_amount is not null and original_price_amount > price_amount
  ) stored,
  search_vector tsvector generated always as (
    public.products_search_vector_from_row(item_name, item_descriptions)
  ) stored,
  raw jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint products_item_link_key unique (item_link)
);

create index if not exists idx_products_store on public.products (store);
-- An empty search and the filter counts read idx_products_listing for many products. The read
-- stays index-only only for pages that vacuum has marked all-visible, and a scrape updates most rows. With
-- the default (20% dead rows) such a read fetched thousands of table pages and got near the statement timeout.
alter table public.products set (autovacuum_vacuum_scale_factor = 0.05);
create index if not exists idx_products_item_name_trgm
  on public.products using gin (item_name gin_trgm_ops);

-- 3) Join table
create table if not exists public.product_tags (
  product_id bigint not null references public.products (id) on delete cascade,
  tag_id bigint not null references public.tags (id) on delete cascade,
  primary key (product_id, tag_id)
);

create index if not exists idx_product_tags_tag on public.product_tags (tag_id);

-- 3b) Category pages a product was seen on (one row per product and page)
create table if not exists public.product_categories (
  product_id bigint not null references public.products (id) on delete cascade,
  category_url text not null,
  site_tags text[] not null default array[]::text[],
  size_ranges text[] not null default array[]::text[],
  first_seen timestamptz not null default now(),
  last_seen timestamptz not null default now(),
  primary key (product_id, category_url)
);

create index if not exists idx_product_categories_url on public.product_categories (category_url);

-- 3c) Photos from the product page (one row per product and image URL)
create table if not exists public.product_images (
  product_id bigint not null references public.products (id) on delete cascade,
  url text not null,
  view text,
  width integer,
  position integer not null default 1,
  primary key (product_id, url)
);

create index if not exists idx_product_images_product on public.product_images (product_id, position);

-- 4) updated_at trigger (public.set_updated_at() is defined in stores.sql, applied first)
drop trigger if exists trg_products_set_updated_at on public.products;

create trigger trg_products_set_updated_at
  before update on public.products
  for each row
  execute function public.set_updated_at();

-- LLM tags per product (enrich command). One row per product; the scraper never writes it.
-- Filter fields use fixed word lists; search_terms are free text for search only.

create table if not exists public.product_enrichment (
  product_id bigint primary key references public.products (id) on delete cascade,
  content_hash text not null,
  tags jsonb not null default '{}'::jsonb,
  search_terms text[] not null default array[]::text[],
  enrichment_model text not null,
  enrichment_version integer not null,
  enriched_at timestamptz not null default now()
);

alter table public.product_enrichment enable row level security;

revoke all on public.product_enrichment from public, anon;
grant select on public.product_enrichment to authenticated;
grant all on public.product_enrichment to service_role;

drop policy if exists product_enrichment_select_authenticated on public.product_enrichment;
create policy product_enrichment_select_authenticated
  on public.product_enrichment
  for select
  to authenticated
  using (true);

-- 4b) Hide products not seen for a long time. Every upsert sets products.last_seen_at. The catalog view and the
-- search functions skip rows older than catalog_stale_days() (default 30; change it with
-- `alter database postgres set app.catalog_stale_days = '45'`). The rows stay in the table, and a later upsert
-- makes the product visible again. updated_at is not used: it also moves when enrichment or a trigger touches the row.
create or replace function public.catalog_stale_days()
returns integer
language sql
stable
set search_path = public, pg_catalog
as $f$
  select coalesce(nullif(current_setting('app.catalog_stale_days', true), '')::integer, 30)
$f$;

create or replace function public.catalog_cutoff()
returns timestamptz
language sql
stable
set search_path = public, pg_catalog
as $f$
  select now() - make_interval(days => public.catalog_stale_days())
$f$;

-- Per store: how many products are hidden. For the scraper run log (service role only).
create or replace function public.hidden_product_counts()
returns table (store text, hidden bigint)
language sql
stable
security invoker
set search_path = public, pg_catalog
as $f$
  select p.store, count(*) from public.products p
  where p.last_seen_at < public.catalog_cutoff()
  group by p.store
  order by p.store
$f$;

revoke execute on function public.hidden_product_counts() from public, anon, authenticated;
grant execute on function public.hidden_product_counts() to service_role;

-- 5) View (invoker: RLS on underlying tables applies)
drop view if exists public.products_with_tags;

create view public.products_with_tags
with (security_invoker = true) as
select
  p.id,
  p.store,
  p.item_name,
  p.item_image_link,
  p.item_image_links,
  p.item_link,
  p.price_text,
  p.price_amount as price,
  p.original_price_amount as original_price,
  p.currency,
  p.description,
  p.brand,
  p.sku,
  coalesce(p.color_name, e.tags ->> 'colour_family') as color_name,
  p.style_group_id,
  p.material,
  p.list_price,
  p.sale_price,
  p.in_stock,
  p.pdp_fetched_at,
  p.item_descriptions,
  p.search_vector,
  p.raw,
  p.created_at,
  p.updated_at,
  p.last_seen_at,
  coalesce(
    (
      select jsonb_agg(jsonb_build_object('id', x.id, 'name', x.name) order by x.name)
      from (
        select t.id, t.name
        from public.product_tags pt
        join public.tags t on t.id = pt.tag_id
        where pt.product_id = p.id
        union
        select t.id, t.name
        from public.product_categories pc
        cross join lateral unnest(pc.site_tags) as st(name)
        join public.tags t on t.name = st.name
        where pc.product_id = p.id
          and pc.last_seen >= (select max(m.last_seen) from public.product_categories m where m.product_id = p.id)
            - make_interval(days => public.catalog_stale_days())
      ) x
    ),
    '[]'::jsonb
  ) as tags
from public.products p
left join public.product_enrichment e on e.product_id = p.id
where p.last_seen_at >= public.catalog_cutoff();

-- The known range names in a JSON list, once each. Anything else gives an empty list.
create or replace function public.json_size_ranges(p jsonb)
returns text[]
language sql
immutable
set search_path = public, pg_catalog
as $f$
  select array(
    select r.name
    from unnest(array['standard', 'plus', 'petite', 'tall', 'big-tall', 'maternity']) with ordinality as r (name, n)
    where case when jsonb_typeof(p) = 'array' then p ? r.name else false end
    order by r.n
  )
$f$;

revoke all on function public.json_size_ranges(jsonb) from public, anon, authenticated;
grant execute on function public.json_size_ranges(jsonb) to service_role;

-- Makes products.size_ranges equal to the ranges of its category pages, its name (raw) and its sizes.
-- A page counts as in sync_product_tags, so a product that leaves a plus page loses the range later.
create or replace function public.sync_product_size_ranges(p_product_id bigint)
returns void
language plpgsql
security definer
set search_path = public, pg_temp
as $ranges$
declare
  v_ranges text[];
begin
  select public.json_size_ranges(
      to_jsonb(p.size_ranges_from_sizes)
      || to_jsonb(public.json_size_ranges(p.raw -> 'size_ranges'))
      || coalesce((
        select jsonb_agg(s.name)
        from public.product_categories pc
        cross join lateral unnest(pc.size_ranges) as s (name)
        where pc.product_id = p.id
          and pc.last_seen >= (select max(m.last_seen) from public.product_categories m where m.product_id = p.id)
            - make_interval(days => public.catalog_stale_days())
      ), '[]')
    )
  into v_ranges
  from public.products p
  where p.id = p_product_id;

  update public.products
    set size_ranges = v_ranges
    where id = p_product_id and size_ranges is distinct from v_ranges;
end;
$ranges$;

revoke all on function public.sync_product_size_ranges(bigint) from public, anon, authenticated;
grant execute on function public.sync_product_size_ranges(bigint) to service_role;

-- Makes product_tags equal to the tags of the category pages of one product. A page counts when its
-- last_seen is at most catalog_stale_days() older than the newest page of the product, so a store that
-- is not scraped for a long time loses nothing. A product whose pages give no tag keeps its tags.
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

  perform public.sync_product_size_ranges(p_product_id);
end;
$sync$;

revoke all on function public.sync_product_tags(bigint) from public, anon, authenticated;
grant execute on function public.sync_product_tags(bigint) to service_role;

-- 6) Upsert from JSON (matches Python Product asdict: item_image_links, item_descriptions, tags)
create or replace function public.upsert_product_from_json(p jsonb)
returns bigint
language plpgsql
security definer
set search_path = public, pg_temp
as $body$
declare
  v_product_id bigint;
  v_tag text;
  v_tag_id bigint;
  v_cat jsonb;
  v_cat_url text;
  v_cat_tags text[];
  v_cat_ranges text[];
  v_sizes jsonb;
  v_sized_ranges text[];
  v_price_text text;
  v_price_numeric numeric(12, 2);
  v_original_price numeric(12, 2);
  v_currency text;
  v_item_link text;
  v_image_links text[];
  v_descriptions text[];
  v_primary_image text;
  v_store_name text;
  v_pdp_fetched timestamptz;
  v_has_pdp boolean;
  v_has_images boolean;
  v_image jsonb;
  v_in_stock boolean;
  v_description text;
  v_brand text;
  v_sku text;
  v_color_name text;
  v_material text;
  v_list_price numeric(12, 2);
  v_sale_price numeric(12, 2);
begin
  v_item_link := nullif(trim(p ->> 'item_link'), '');
  if v_item_link is null then
    raise exception 'item_link is required';
  end if;

  -- Nothing new since the last save: only mark the product as seen (trg_products_set_updated_at moves
  -- updated_at, so the stale delete keeps the row). Nothing else is written, apart from category pages
  -- whose last_seen is more than 7 days old. "Nothing new" means that raw equals the payload, or holds
  -- more tags and category pages than it and is otherwise equal: a product on several category pages is
  -- saved during a run with only the pages read so far.
  update public.products
    set last_seen_at = now()
    where item_link = v_item_link
      and raw - 'tags' - 'categories' = p - 'tags' - 'categories'
      and coalesce(raw -> 'tags', '[]') @> coalesce(p -> 'tags', '[]')
      and not exists (
        select jsonb_array_elements(case when jsonb_typeof(p -> 'categories') = 'array' then p -> 'categories' else '[]' end)
        except
        select jsonb_array_elements(case when jsonb_typeof(raw -> 'categories') = 'array' then raw -> 'categories' else '[]' end)
      )
    returning id into v_product_id;
  if found then
    if jsonb_typeof(p -> 'categories') = 'array' then
      update public.product_categories
        set last_seen = now()
        where product_id = v_product_id
          and last_seen < now() - interval '7 days'
          and category_url in (select trim(c ->> 'url') from jsonb_array_elements(p -> 'categories') c);
      -- A page that the store took the product off is not refreshed, so it can be old now.
      if found then
        perform public.sync_product_tags(v_product_id);
      end if;
    end if;
    return v_product_id;
  end if;

  v_store_name := nullif(trim(coalesce(p ->> 'store', '')), '');
  if v_store_name is not null then
    insert into public.stores (name)
    values (v_store_name)
    on conflict (name) do update
      set updated_at = now();
  end if;

  v_price_text := p ->> 'price';
  -- Numbers come from the scraper (price_amount, original_price_amount, currency) and are stored as given.
  v_original_price := nullif(trim(coalesce(p ->> 'original_price_amount', '')), '')::numeric;
  v_currency := nullif(trim(coalesce(p ->> 'currency', '')), '');
  if nullif(trim(coalesce(p ->> 'price_amount', '')), '') is not null then
    v_price_numeric := (p ->> 'price_amount')::numeric;
  else
    -- Fallback for old clients that send only the text. Remove in a later ticket.
    begin
      v_price_numeric := nullif(
        regexp_replace(coalesce(v_price_text, ''), '[^0-9\.]', '', 'g'),
        ''
      )::numeric;
    exception
      when others then
        v_price_numeric := null;
    end;
  end if;

  select coalesce(
    array(
      select jsonb_array_elements_text
      from jsonb_array_elements_text(coalesce(p -> 'item_image_links', '[]'::jsonb))
    ),
    array[]::text[]
  )
  into v_image_links;

  select coalesce(
    array(
      select jsonb_array_elements_text
      from jsonb_array_elements_text(coalesce(p -> 'item_descriptions', '[]'::jsonb))
    ),
    array[]::text[]
  )
  into v_descriptions;

  -- Product page facts (scraping/pdp.py) arrive only after a product page was read. A listing-only
  -- upsert sends pdp_fetched_at null and must not blank earlier page facts or their photos.
  v_pdp_fetched := nullif(trim(coalesce(p ->> 'pdp_fetched_at', '')), '')::timestamptz;
  v_has_pdp := v_pdp_fetched is not null;
  if v_has_pdp then
    v_in_stock := case lower(coalesce(p ->> 'in_stock', ''))
      when 'true' then true when 'false' then false else null end;
    v_description := nullif(trim(coalesce(p ->> 'description', '')), '');
    v_brand := nullif(trim(coalesce(p ->> 'brand', '')), '');
    v_sku := nullif(trim(coalesce(p ->> 'sku', '')), '');
    v_color_name := nullif(trim(coalesce(p ->> 'color_name', '')), '');
    v_material := nullif(trim(coalesce(p ->> 'material', '')), '');
    v_list_price := nullif(trim(coalesce(p ->> 'list_price', '')), '')::numeric;
    v_sale_price := nullif(trim(coalesce(p ->> 'sale_price', '')), '')::numeric;
  end if;
  -- A gallery (scraping/scene7.py) sends product_images without a product page read.
  v_has_images := coalesce(jsonb_typeof(p -> 'product_images') = 'array' and jsonb_array_length(p -> 'product_images') > 0, false);

  v_primary_image := nullif(trim(p ->> 'item_image_link'), '');
  if v_primary_image is null and cardinality(v_image_links) > 0 then
    v_primary_image := v_image_links[1];
  end if;

  if coalesce(cardinality(v_image_links), 0) = 0 and v_primary_image is not null then
    v_image_links := array[v_primary_image];
  end if;

  v_sizes := case when jsonb_typeof(p -> 'sizes') = 'array' then p -> 'sizes' else '[]'::jsonb end;
  v_sized_ranges := public.json_size_ranges(p -> 'sized_ranges');

  insert into public.products (
    store,
    item_name,
    item_image_link,
    item_image_links,
    item_link,
    price_text,
    price_amount,
    original_price_amount,
    currency,
    item_descriptions,
    raw,
    style_group_id,
    description,
    brand,
    sku,
    color_name,
    material,
    list_price,
    sale_price,
    in_stock,
    pdp_fetched_at,
    sizes,
    size_ranges_from_sizes
  )
  values (
    coalesce(v_store_name, ''),
    coalesce(nullif(trim(p ->> 'item_name'), ''), ''),
    v_primary_image,
    v_image_links,
    v_item_link,
    v_price_text,
    v_price_numeric,
    v_original_price,
    v_currency,
    v_descriptions,
    p,
    -- Colour variants of one style share this id (set by the scraper).
    nullif(trim(coalesce(p ->> 'style_group_id', '')), ''),
    v_description,
    v_brand,
    v_sku,
    v_color_name,
    v_material,
    v_list_price,
    v_sale_price,
    v_in_stock,
    v_pdp_fetched,
    v_sizes,
    v_sized_ranges
  )
  on conflict (item_link) do update set
    store = excluded.store,
    item_name = excluded.item_name,
    -- item_image_links stays filled from product_images until the app reads that table
    item_image_link = case
      when not v_has_pdp and not v_has_images and exists (select 1 from public.product_images i where i.product_id = public.products.id)
        then public.products.item_image_link
      else excluded.item_image_link
    end,
    item_image_links = case
      when not v_has_pdp and not v_has_images and exists (select 1 from public.product_images i where i.product_id = public.products.id)
        then public.products.item_image_links
      else excluded.item_image_links
    end,
    price_text = excluded.price_text,
    price_amount = excluded.price_amount,
    original_price_amount = excluded.original_price_amount,
    currency = excluded.currency,
    item_descriptions = excluded.item_descriptions,
    raw = excluded.raw,
    last_seen_at = now(),
    -- A payload without a style group keeps the old value.
    style_group_id = coalesce(excluded.style_group_id, public.products.style_group_id),
    -- Page facts change only with a product page read.
    description = case when v_has_pdp then excluded.description else public.products.description end,
    brand = case when v_has_pdp then excluded.brand else public.products.brand end,
    sku = case when v_has_pdp then excluded.sku else public.products.sku end,
    color_name = case when v_has_pdp then excluded.color_name else public.products.color_name end,
    material = case when v_has_pdp then excluded.material else public.products.material end,
    list_price = case when v_has_pdp then excluded.list_price else public.products.list_price end,
    sale_price = case when v_has_pdp then excluded.sale_price else public.products.sale_price end,
    in_stock = case when v_has_pdp then excluded.in_stock else public.products.in_stock end,
    pdp_fetched_at = coalesce(excluded.pdp_fetched_at, public.products.pdp_fetched_at),
    -- A listing save has no sizes: keep the saved ones and the ranges they give.
    sizes = case when excluded.sizes = '[]' then public.products.sizes else excluded.sizes end,
    size_ranges_from_sizes = case
      when excluded.sizes = '[]' then public.products.size_ranges_from_sizes
      else excluded.size_ranges_from_sizes
    end
  returning id into v_product_id;

  -- The photos (page or gallery) replace the earlier set, in order.
  if jsonb_typeof(p -> 'product_images') = 'array' and jsonb_array_length(p -> 'product_images') > 0 then
    delete from public.product_images where product_id = v_product_id;
    for v_image in select * from jsonb_array_elements(p -> 'product_images')
    loop
      if nullif(trim(coalesce(v_image ->> 'url', '')), '') is null then
        continue;
      end if;
      insert into public.product_images (product_id, url, view, width, position)
      values (
        v_product_id,
        trim(v_image ->> 'url'),
        nullif(trim(coalesce(v_image ->> 'view', '')), ''),
        nullif(v_image ->> 'width', '')::integer,
        coalesce(nullif(v_image ->> 'position', '')::integer, 1)
      )
      on conflict (product_id, url) do update
        set view = excluded.view, width = excluded.width, position = excluded.position;
    end loop;
  end if;

  -- The payload tags. They stay only for a product whose category pages give no tag (see below).
  if p ? 'tags' and jsonb_typeof(p -> 'tags') = 'array' then
    for v_tag in
      select jsonb_array_elements_text
      from jsonb_array_elements_text(p -> 'tags')
    loop
      if v_tag is null or length(trim(v_tag)) = 0 then
        continue;
      end if;

      insert into public.tags (name)
      values (v_tag)
      on conflict (name) do update set name = public.tags.name
      returning id into v_tag_id;

      insert into public.product_tags (product_id, tag_id)
      values (v_product_id, v_tag_id)
      on conflict (product_id, tag_id) do nothing;
    end loop;
  end if;

  -- One row per category page the product was seen on.
  if p ? 'categories' and jsonb_typeof(p -> 'categories') = 'array' then
    for v_cat in select * from jsonb_array_elements(p -> 'categories')
    loop
      v_cat_url := nullif(trim(coalesce(v_cat ->> 'url', '')), '');
      if v_cat_url is null then
        continue;
      end if;

      select coalesce(array(
        select jsonb_array_elements_text
        from jsonb_array_elements_text(
          case when jsonb_typeof(v_cat -> 'tags') = 'array' then v_cat -> 'tags' else '[]'::jsonb end
        )
        where length(trim(jsonb_array_elements_text)) > 0
      ), array[]::text[])
      into v_cat_tags;

      v_cat_ranges := public.json_size_ranges(v_cat -> 'size_ranges');

      insert into public.product_categories (product_id, category_url, site_tags, size_ranges)
      values (v_product_id, v_cat_url, v_cat_tags, v_cat_ranges)
      on conflict (product_id, category_url) do update
        set site_tags = excluded.site_tags,
            size_ranges = excluded.size_ranges,
            last_seen = now();
    end loop;
  end if;

  -- The category pages decide the tags: add the missing ones, remove the rest.
  perform public.sync_product_tags(v_product_id);

  return v_product_id;
end;
$body$;

-- Privileges: catalog readable by signed-in clients; writes via service role (bypasses RLS) or Edge Functions
grant usage on schema public to anon, authenticated, service_role;

revoke execute on function public.upsert_product_from_json(jsonb) from public, anon, authenticated;
grant execute on function public.upsert_product_from_json(jsonb) to service_role;

-- 6b) Batch upsert (loops over the function above)
create or replace function public.upsert_products_from_json(p jsonb[])
returns bigint[]
language plpgsql
security definer
set search_path = public, pg_temp
as $body$
declare
  v_item jsonb;
  v_ids bigint[] := array[]::bigint[];
begin
  foreach v_item in array coalesce(p, array[]::jsonb[]) loop
    v_ids := v_ids || public.upsert_product_from_json(v_item);
  end loop;
  return v_ids;
end;
$body$;

revoke execute on function public.upsert_products_from_json(jsonb[]) from public, anon, authenticated;
grant execute on function public.upsert_products_from_json(jsonb[]) to service_role;

alter table public.products enable row level security;
alter table public.tags enable row level security;
alter table public.product_tags enable row level security;
alter table public.product_categories enable row level security;
alter table public.product_images enable row level security;

drop policy if exists products_select_authenticated on public.products;
create policy products_select_authenticated
  on public.products
  for select
  to authenticated
  using (true);

drop policy if exists tags_select_authenticated on public.tags;
create policy tags_select_authenticated
  on public.tags
  for select
  to authenticated
  using (true);

drop policy if exists product_tags_select_authenticated on public.product_tags;
create policy product_tags_select_authenticated
  on public.product_tags
  for select
  to authenticated
  using (true);

drop policy if exists product_categories_select_authenticated on public.product_categories;
create policy product_categories_select_authenticated
  on public.product_categories
  for select
  to authenticated
  using (true);

drop policy if exists product_images_select_authenticated on public.product_images;
create policy product_images_select_authenticated
  on public.product_images
  for select
  to authenticated
  using (true);

-- 6) search_catalog (same as migrations/20261220120000_search_catalog.sql, without the backfill)

create index if not exists idx_products_search_doc on public.products using gin (search_doc);
create index if not exists idx_products_facets on public.products using gin (facets);
create index if not exists idx_products_price_amount on public.products (price_amount);
-- idx_products_item_name_trgm (pg_trgm GIN on item_name) already exists.

-- Holds every column that an empty search filters on, so it does not read the wide table rows.
create index if not exists idx_products_listing
  on public.products (id) include (last_seen_at, store, facets, price_amount, on_sale);

-- Newest first, for the app query on products_with_tags.
create index if not exists idx_products_created_at on public.products (created_at desc, id desc);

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
  before insert or update of item_name, item_descriptions, description, brand, store, color_name, material, size_ranges, sizes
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
-- For a call for one store or a few stores, as for the later pages of the feed.
create index if not exists idx_product_search_store on public.product_search (store);
-- For the typo match of a search.
create index if not exists idx_product_search_name_trgm on public.product_search using gin (item_name gin_trgm_ops);
analyze public.product_search;

-- One page of results. Rank is 1 + ts_rank_cd for full-text matches and the trigram similarity (below 1) for typo
-- matches, so typo matches come after all full-text matches. Page with (cursor_rank, cursor_id) from the last row.
-- An empty query returns every product that passes the filters, newest id first (rank 0).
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

revoke execute on function public.search_catalog(text, text[], text, text, text[], numeric, numeric, boolean, int, real, bigint, text[], text[], text[], jsonb, text, int) from public, anon;
revoke execute on function public.search_catalog_facets(text, text[], text, text, text[], numeric, numeric, boolean, text[], text[], text[], jsonb, text) from public, anon;
grant execute on function public.search_catalog(text, text[], text, text, text[], numeric, numeric, boolean, int, real, bigint, text[], text[], text[], jsonb, text, int) to authenticated;
grant execute on function public.search_catalog_facets(text, text[], text, text, text[], numeric, numeric, boolean, text[], text[], text[], jsonb, text) to authenticated;

-- 7) newest_products_by_store (same as migrations/20261223140000_newest_products_by_store.sql)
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

-- 8) shuffled_products_by_store (same as migrations/20261226130000_shuffled_products_by_store.sql)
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

revoke all on function public.shuffled_products_by_store(bigint, text[], text, text, text[], numeric, numeric, boolean, int, jsonb, int, text[], text[], text[], jsonb, text) from public, anon, service_role;
grant execute on function public.shuffled_products_by_store(bigint, text[], text, text, text[], numeric, numeric, boolean, int, jsonb, int, text[], text[], text[], jsonb, text) to authenticated;

-- Read-only rights for the app roles (same as migrations/20261223130000_read_only_catalog_grants.sql).
-- Last in the file, so every object above exists.
-- Catalog: signed-in users read, nobody else. Row level security does not control TRUNCATE, so revoke the table
-- rights themselves. Writes go through the service role.
revoke all on public.products, public.product_tags, public.product_categories, public.product_images, public.product_enrichment, public.tags, public.search_synonyms, public.products_with_tags
  from public, anon, authenticated;
grant select on public.products, public.product_tags, public.product_categories, public.product_images, public.product_enrichment, public.tags, public.search_synonyms, public.products_with_tags
  to authenticated;
revoke all on sequence public.products_id_seq, public.tags_id_seq from public, anon, authenticated;

-- Functions of triggers and generated columns. Only writers run them.
revoke execute on function public.products_search_vector_from_row(text, text[]) from public, anon, authenticated;
grant execute on function public.products_search_vector_from_row(text, text[]) to service_role;
revoke execute on function public.product_search_doc(public.products) from public, anon, authenticated;
grant execute on function public.product_search_doc(public.products) to service_role;
revoke execute on function public.product_search_facets(public.products) from public, anon, authenticated;
grant execute on function public.product_search_facets(public.products) to service_role;
revoke execute on function public.products_refresh_search() from public, anon, authenticated;
grant execute on function public.products_refresh_search() to service_role;
revoke execute on function public.product_enrichment_refresh_search() from public, anon, authenticated;
grant execute on function public.product_enrichment_refresh_search() to service_role;
revoke execute on function public.set_updated_at() from public, anon, authenticated;
grant execute on function public.set_updated_at() to service_role;

-- search_catalog runs with the rights of the caller, so signed-in users need its helpers.
revoke execute on function public.search_catalog_tsquery(text) from public, anon;
grant execute on function public.search_catalog_tsquery(text) to authenticated, service_role;
revoke execute on function public.catalog_cutoff() from public, anon;
grant execute on function public.catalog_cutoff() to authenticated, service_role;
revoke execute on function public.catalog_stale_days() from public, anon;
grant execute on function public.catalog_stale_days() to authenticated, service_role;

-- rls_auto_enable is an event trigger function made outside this repo; it is not on every database.
do $$
begin
  if to_regprocedure('public.rls_auto_enable()') is not null then
    revoke execute on function public.rls_auto_enable() from public, anon, authenticated;
  end if;
end
$$;

-- Signed-out users read the catalog (same as migrations/20261231130000_anon_read_catalog.sql). After the
-- revokes above, so that a second run of this file keeps these rights.
-- anon reads only the columns that the app and the three functions read. products.raw stays closed.
-- The functions run with the rights of the caller, so anon needs these columns and the helper functions.
-- A migration that drops and recreates one of these functions must grant it to anon again.
grant select (id, store, item_name, item_image_link, item_image_links, item_link, price_text, price_amount,
  original_price_amount, on_sale, item_descriptions, color_name, style_group_id, sizes, size_ranges,
  facets, search_doc, last_seen_at) on public.products to anon;
grant select (id, name) on public.tags to anon;
grant select (product_id, tag_id) on public.product_tags to anon;
grant select (product_id, tags) on public.product_enrichment to anon;
grant select (term, expands_to) on public.search_synonyms to anon;

drop policy if exists products_select_anon on public.products;
create policy products_select_anon on public.products for select to anon using (true);
drop policy if exists tags_select_anon on public.tags;
create policy tags_select_anon on public.tags for select to anon using (true);
drop policy if exists product_tags_select_anon on public.product_tags;
create policy product_tags_select_anon on public.product_tags for select to anon using (true);
drop policy if exists product_enrichment_select_anon on public.product_enrichment;
create policy product_enrichment_select_anon on public.product_enrichment for select to anon using (true);
drop policy if exists search_synonyms_select_anon on public.search_synonyms;
create policy search_synonyms_select_anon on public.search_synonyms for select to anon using (true);

grant execute on function public.search_catalog(text, text[], text, text, text[], numeric, numeric, boolean, int, real, bigint, text[], text[], text[], jsonb, text, int) to anon;
grant execute on function public.search_catalog_facets(text, text[], text, text, text[], numeric, numeric, boolean, text[], text[], text[], jsonb, text) to anon;
grant execute on function public.shuffled_products_by_store(bigint, text[], text, text, text[], numeric, numeric, boolean, int, jsonb, int, text[], text[], text[], jsonb, text) to anon;
grant execute on function public.search_catalog_tsquery(text) to anon;
grant execute on function public.catalog_cutoff() to anon;
grant execute on function public.catalog_stale_days() to anon;
grant execute on function public.catalog_filter(text[], text[], text[], jsonb) to anon;
grant execute on function public.catalog_who_level(text[], public.catalog_filter) to anon;
grant execute on function public.catalog_range_level(text[], public.catalog_filter) to anon;
grant execute on function public.catalog_size_level(text[], public.catalog_filter) to anon;
grant execute on function public.catalog_match_level(text[], public.catalog_filter) to anon;

-- A feed call with list filters takes about 3 seconds, so the 3 seconds that Supabase gives anon is too short.
-- Signed-in users have 8 seconds.
alter role anon set statement_timeout = '6s';
notify pgrst, 'reload config';
