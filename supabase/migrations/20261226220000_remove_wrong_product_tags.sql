-- Saved products keep only the tags of the category pages where they were found. Until now a save only added
-- tags, so a corrected tag rule left the wrong tag on every saved product.
--
-- 1. sync_product_tags() and a new upsert_product_from_json: each save now also removes tags.
-- 2. products_with_tags ignores the same old category pages, so it does not bring a removed tag back.
-- 3. A one-time repair of product_tags. Every removed and added tag is copied first to
--    product_tags_repair_backup (no API access; drop it once the repair is settled).
--
-- Deploy after a scrape with the corrected tag rules, and not during a scrape.
-- Rollback: supabase/rollbacks/20261226220000_remove_wrong_product_tags.down.sql
--
-- Run this dry-run query first. It changes nothing and reports, for each store, how many tags the repair
-- removes and adds, and on how many products.
/*
-- dry-run:start
with page_tags as (
  select c.product_id, s.tag
  from (
    select product_id, site_tags, last_seen, max(last_seen) over (partition by product_id) as newest
    from public.product_categories
  ) c
  cross join lateral unnest(c.site_tags) as s (tag)
  where c.last_seen >= c.newest - make_interval(days => public.catalog_stale_days())
  group by c.product_id, s.tag
),
current_tags as (
  select pt.product_id, pt.tag_id, t.name as tag
  from public.product_tags pt join public.tags t on t.id = pt.tag_id
),
diff as (
  select c.product_id, c.tag, 'removed' as action
  from current_tags c
  where exists (select 1 from page_tags g where g.product_id = c.product_id)
    and not exists (select 1 from page_tags g where g.product_id = c.product_id and g.tag = c.tag)
  union all
  select g.product_id, g.tag, 'added'
  from page_tags g
  where not exists (select 1 from current_tags c where c.product_id = g.product_id and c.tag = g.tag)
)
select p.store,
  count(*) filter (where d.action = 'removed') as removed,
  count(*) filter (where d.action = 'added') as added,
  count(distinct d.product_id) as products
from diff d join public.products p on p.id = d.product_id
group by p.store
order by p.store;
-- dry-run:end
*/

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
    pdp_fetched_at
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
    v_pdp_fetched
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
    pdp_fetched_at = coalesce(excluded.pdp_fetched_at, public.products.pdp_fetched_at)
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

      insert into public.product_categories (product_id, category_url, site_tags)
      values (v_product_id, v_cat_url, v_cat_tags)
      on conflict (product_id, category_url) do update
        set site_tags = excluded.site_tags,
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

create or replace view public.products_with_tags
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

create table if not exists public.product_tags_repair_backup (
  product_id bigint not null,
  tag_id bigint not null,
  action text not null check (action in ('removed', 'added')),
  rolled_back_at timestamptz,
  primary key (product_id, tag_id)
);

-- The table is in the exposed schema: signed-in and anonymous users may not read or write it.
alter table public.product_tags_repair_backup enable row level security;
revoke all on public.product_tags_repair_backup from public, anon, authenticated;
grant all on public.product_tags_repair_backup to service_role;

-- One block, so that any error undoes the whole repair, however the file is run.
do $$
declare
  n_removed bigint;
  n_added bigint;
begin
  -- Reads go on; a scrape waits until the repair is done.
  lock table public.product_tags, public.product_categories in share row exclusive mode;

  drop table if exists tag_repair_plan;
  create temporary table tag_repair_plan on commit drop as
  with page_tags as (
    select c.product_id, s.tag
    from (
      select product_id, site_tags, last_seen, max(last_seen) over (partition by product_id) as newest
      from public.product_categories
    ) c
    cross join lateral unnest(c.site_tags) as s (tag)
    where c.last_seen >= c.newest - make_interval(days => public.catalog_stale_days())
    group by c.product_id, s.tag
  ),
  current_tags as (
    select pt.product_id, pt.tag_id, t.name as tag
    from public.product_tags pt join public.tags t on t.id = pt.tag_id
  ),
  diff as (
    select c.product_id, c.tag, 'removed' as action
    from current_tags c
    where exists (select 1 from page_tags g where g.product_id = c.product_id)
      and not exists (select 1 from page_tags g where g.product_id = c.product_id and g.tag = c.tag)
    union all
    select g.product_id, g.tag, 'added'
    from page_tags g
    where not exists (select 1 from current_tags c where c.product_id = g.product_id and c.tag = g.tag)
  )
  select product_id, tag, action from diff;

  if not exists (select 1 from tag_repair_plan) then
    raise notice 'tag repair: nothing to do';
    return;
  end if;

  -- A second repair would mix its rows with the only copy from the first one.
  if exists (select 1 from public.product_tags_repair_backup where rolled_back_at is null) then
    raise exception 'tag repair: the backup of an earlier repair is still there; nothing was changed';
  end if;
  delete from public.product_tags_repair_backup;

  insert into public.tags (name)
  select distinct r.tag from tag_repair_plan r
  where not exists (select 1 from public.tags t where t.name = r.tag)
  on conflict (name) do nothing;

  insert into public.product_tags_repair_backup (product_id, tag_id, action)
  select r.product_id, t.id, r.action from tag_repair_plan r join public.tags t on t.name = r.tag;

  delete from public.product_tags pt
  using public.product_tags_repair_backup b
  where b.action = 'removed' and pt.product_id = b.product_id and pt.tag_id = b.tag_id;
  get diagnostics n_removed = row_count;

  insert into public.product_tags (product_id, tag_id)
  select b.product_id, b.tag_id from public.product_tags_repair_backup b where b.action = 'added';
  get diagnostics n_added = row_count;

  raise notice 'tag repair: removed % tags, added %', n_removed, n_added;
end;
$$;
