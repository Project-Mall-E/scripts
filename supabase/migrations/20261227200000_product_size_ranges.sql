-- Size ranges (plus, petite, tall, big and tall, maternity) and sizes of each product.
-- Saved products get values at the next normal scrape of their store; there is no backfill. saved_early in
-- the dry run counts products that the new scraper saved before this deploy; only their raw value changes.
-- Do not deploy during a scrape.
-- Rollback: supabase/rollbacks/20261227200000_product_size_ranges.down.sql
--
-- Dry run (read only). Expected before the deploy: 0 new columns, 0 new functions, and the two functions
-- that this replaces.
-- dry-run:start
-- select
--   (select count(*) from information_schema.columns where table_schema = 'public'
--      and column_name in ('size_ranges', 'sizes', 'size_ranges_from_sizes')) as new_columns,
--   (select count(*) from pg_proc where pronamespace = 'public'::regnamespace
--      and proname in ('json_size_ranges', 'sync_product_size_ranges')) as new_functions,
--   (select md5(prosrc) from pg_proc where oid = 'public.upsert_product_from_json(jsonb)'::regprocedure) as upsert_md5,
--   (select md5(prosrc) from pg_proc where oid = 'public.sync_product_tags(bigint)'::regprocedure) as sync_md5,
--   (select count(*) from public.products) as products,
--   (select count(*) from public.products where raw ?| array['size_ranges', 'sized_ranges', 'sizes']) as saved_early;
-- dry-run:end

alter table public.products
  add column if not exists size_ranges text[] not null default array[]::text[]
    constraint products_size_ranges_known
      check (size_ranges <@ array['standard', 'plus', 'petite', 'tall', 'big-tall', 'maternity']),
  add column if not exists sizes jsonb not null default '[]'::jsonb,
  add column if not exists size_ranges_from_sizes text[] not null default array[]::text[];

alter table public.product_categories
  add column if not exists size_ranges text[] not null default array[]::text[];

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

revoke execute on function public.upsert_product_from_json(jsonb) from public, anon, authenticated;
grant execute on function public.upsert_product_from_json(jsonb) to service_role;

-- The scraper can be newer than this database: then it saved the new fields in raw, where nothing read them.
-- Take them out, so that the next save of such a product is a change and fills the columns.
update public.products
  set raw = raw - 'size_ranges' - 'sized_ranges' - 'sizes'
  where raw ?| array['size_ranges', 'sized_ranges', 'sizes']
    and size_ranges = '{}' and size_ranges_from_sizes = '{}' and sizes = '[]';
