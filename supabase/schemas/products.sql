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
  search_vector tsvector generated always as (
    public.products_search_vector_from_row(item_name, item_descriptions)
  ) stored,
  raw jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint products_item_link_key unique (item_link)
);

create index if not exists idx_products_store on public.products (store);
create index if not exists idx_products_style_group on public.products (style_group_id);
create index if not exists idx_products_item_name
  on public.products (lower(item_name) text_pattern_ops);
create index if not exists idx_products_item_name_trgm
  on public.products using gin (item_name gin_trgm_ops);
create index if not exists idx_products_item_descriptions
  on public.products using gin (item_descriptions);
create index if not exists idx_products_search_vector
  on public.products using gin (search_vector);

-- 3) Join table
create table if not exists public.product_tags (
  product_id bigint not null references public.products (id) on delete cascade,
  tag_id bigint not null references public.tags (id) on delete cascade,
  primary key (product_id, tag_id)
);

create index if not exists idx_product_tags_product on public.product_tags (product_id);
create index if not exists idx_product_tags_tag on public.product_tags (tag_id);

-- 3b) Category pages a product was seen on (one row per product and page)
create table if not exists public.product_categories (
  product_id bigint not null references public.products (id) on delete cascade,
  category_url text not null,
  site_tags text[] not null default array[]::text[],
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
      ) x
    ),
    '[]'::jsonb
  ) as tags
from public.products p
left join public.product_enrichment e on e.product_id = p.id;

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
begin
  v_item_link := nullif(trim(p ->> 'item_link'), '');
  if v_item_link is null then
    raise exception 'item_link is required';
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
  -- A gallery (scraping/scene7.py) sends product_images without a product page read.
  v_has_images := coalesce(jsonb_typeof(p -> 'product_images') = 'array' and jsonb_array_length(p -> 'product_images') > 0, false);

  v_primary_image := nullif(trim(p ->> 'item_image_link'), '');
  if v_primary_image is null and cardinality(v_image_links) > 0 then
    v_primary_image := v_image_links[1];
  end if;

  if coalesce(cardinality(v_image_links), 0) = 0 and v_primary_image is not null then
    v_image_links := array[v_primary_image];
  end if;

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
    raw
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
    p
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
    raw = excluded.raw
  returning id into v_product_id;

  if nullif(trim(coalesce(p ->> 'style_group_id', '')), '') is not null then
    update public.products
      set style_group_id = trim(p ->> 'style_group_id')
      where id = v_product_id;
  end if;

  if v_has_pdp then
    v_in_stock := case lower(coalesce(p ->> 'in_stock', ''))
      when 'true' then true when 'false' then false else null end;
    update public.products set
      description = nullif(trim(coalesce(p ->> 'description', '')), ''),
      brand = nullif(trim(coalesce(p ->> 'brand', '')), ''),
      sku = nullif(trim(coalesce(p ->> 'sku', '')), ''),
      color_name = nullif(trim(coalesce(p ->> 'color_name', '')), ''),
      material = nullif(trim(coalesce(p ->> 'material', '')), ''),
      list_price = nullif(trim(coalesce(p ->> 'list_price', '')), '')::numeric,
      sale_price = nullif(trim(coalesce(p ->> 'sale_price', '')), '')::numeric,
      in_stock = v_in_stock,
      pdp_fetched_at = v_pdp_fetched
    where id = v_product_id;
  end if;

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

  -- Tags only accumulate: a product seen on several category pages, or in several runs,
  -- keeps every tag. Nothing is deleted here.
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

      insert into public.product_categories (product_id, category_url, site_tags)
      values (v_product_id, v_cat_url, v_cat_tags)
      on conflict (product_id, category_url) do update
        set site_tags = excluded.site_tags,
            last_seen = now();
    end loop;
  end if;

  return v_product_id;
end;
$body$;

-- Privileges: catalog readable by signed-in clients; writes via service role (bypasses RLS) or Edge Functions
grant usage on schema public to anon, authenticated, service_role;

grant select on public.products to authenticated;
grant select on public.tags to authenticated;
grant select on public.product_tags to authenticated;
grant select on public.product_categories to authenticated;
grant select on public.product_images to authenticated;
grant select on public.products_with_tags to authenticated;

revoke execute on function public.upsert_product_from_json(jsonb) from public, anon, authenticated;
grant execute on function public.upsert_product_from_json(jsonb) to service_role;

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
