-- Colour variants: products.style_group_id groups the colours of one style.
-- products_with_tags and search_products return style_group_id and color_name. color_name falls back
-- to the LLM colour family when the store gave none. The scraper sets style_group_id (BaseScraper.style_group_id).

alter table public.products add column if not exists style_group_id text;
create index if not exists idx_products_style_group on public.products (style_group_id);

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

grant select on public.products_with_tags to authenticated;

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

  -- Colour variants of one style share this id (set by the scraper). A payload without it keeps the old value.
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

revoke execute on function public.upsert_product_from_json(jsonb) from public, anon, authenticated;
grant execute on function public.upsert_product_from_json(jsonb) to service_role;

drop function if exists public.search_products(text, int);

create function public.search_products(q text, result_limit int default 80)
returns table (
  id bigint,
  store text,
  item_name text,
  item_image_link text,
  item_image_links text[],
  item_link text,
  price_text text,
  price numeric,
  item_descriptions text[],
  tags jsonb,
  style_group_id text,
  color_name text,
  match_score numeric,
  rank_ts real
)
language plpgsql
stable
security invoker
set search_path = public, pg_catalog
as $func$
declare
  lim int := greatest(1, least(coalesce(result_limit, 80), 200));
  tsq tsquery;
begin
  begin
    if trim(coalesce(q, '')) = '' then
      tsq := null;
    else
      tsq := plainto_tsquery('english', left(trim(q), 200));
    end if;
  exception
    when others then
      tsq := null;
  end;

  return query
  with tokens as (
    -- Cap query length (200 chars) and token count (8); escape \ % _ so user input is literal in LIKE/ILIKE.
    select (
      array_remove(
        regexp_split_to_array(
          replace(replace(replace(lower(trim(left(coalesce(q, ''), 200))), '\', '\\'), '%', '\%'), '_', '\_'),
          '\s+'
        ),
        ''
      )
    )[1:8] as arr
  ),
  ntok as (
    select coalesce(cardinality(arr), 0) as n from tokens
  ),
  token_rows as (
    select
      p.id as product_id,
      u.idx,
      u.tok,
      (
        p.item_name ilike '%' || u.tok || '%'
        or lower(array_to_string(coalesce(p.item_descriptions, array[]::text[]), ' '))
           like '%' || u.tok || '%'
        or p.store ilike '%' || u.tok || '%'
        or exists (
          select 1
          from public.product_tags pt
          join public.tags tg on tg.id = pt.tag_id
          where pt.product_id = p.id
            and lower(tg.name) like '%' || u.tok || '%'
        )
        or (
          length(u.tok) >= 2
          and p.search_vector @@ plainto_tsquery('english', u.tok)
        )
      ) as tok_hit
    from public.products p
    cross join tokens t
    cross join lateral unnest(t.arr) with ordinality as u(tok, idx)
    where cardinality(t.arr) > 0
  ),
  stats as (
    select
      tr.product_id,
      (select ntok.n from ntok) as n_tok,
      count(*) filter (where tr.tok_hit)::int as match_count,
      case
        when count(*) filter (where tr.tok_hit) = 1
        then min(tr.idx) filter (where tr.tok_hit)
      end as only_token_idx
    from token_rows tr
    group by tr.product_id
    having count(*) filter (where tr.tok_hit) >= 1
  ),
  filtered as (
    select p.*
    from public.products p
    join stats s on s.product_id = p.id
  ),
  ranked as (
    select
      f.id,
      f.store,
      f.item_name,
      f.item_image_link,
      f.item_image_links,
      f.item_link,
      f.price_text,
      f.price_amount,
      f.item_descriptions,
      f.style_group_id,
      coalesce(f.color_name, (select e.tags ->> 'colour_family' from public.product_enrichment e where e.product_id = f.id)) as color_name,
      s.match_count,
      s.n_tok,
      s.only_token_idx,
      case
        when s.match_count = s.n_tok
          and s.n_tok = 2
          and lower(
            coalesce(f.item_name, '') || ' '
            || array_to_string(coalesce(f.item_descriptions, array[]::text[]), ' ')
          ) like '%'
            || (select t.arr[1] from tokens t)
            || '%'
            || (select t.arr[2] from tokens t)
            || '%'
        then 1
        else 0
      end as phrase_in_order,
      (
        select coalesce(
          sum(
            (case
              when lower(array_to_string(coalesce(f.item_descriptions, array[]::text[]), ' '))
                   like '%' || tok || '%'
              then 4 else 0 end)
            + (case when f.item_name ilike '%' || tok || '%' then 2 else 0 end)
            + (case
                when exists (
                  select 1
                  from public.product_tags pt
                  join public.tags tg on tg.id = pt.tag_id
                  where pt.product_id = f.id
                    and lower(tg.name) like '%' || tok || '%'
                )
                then 1 else 0 end)
            + (case when f.store ilike '%' || tok || '%' then 1 else 0 end)
          ),
          0
        )::numeric
        from unnest((select tokens.arr from tokens)) as tok
      ) as ms,
      case
        when tsq is not null and f.search_vector @@ tsq then ts_rank_cd(f.search_vector, tsq)
        else 0::float
      end as rts
    from filtered f
    join stats s on s.product_id = f.id
  )
  select
    r.id,
    r.store,
    r.item_name,
    r.item_image_link,
    r.item_image_links,
    r.item_link,
    r.price_text,
    r.price_amount as price,
    r.item_descriptions,
    coalesce(
      (
        select jsonb_agg(
          jsonb_build_object('id', tg.id, 'name', tg.name)
          order by tg.name
        )
        from public.product_tags pt
        join public.tags tg on tg.id = pt.tag_id
        where pt.product_id = r.id
      ),
      '[]'::jsonb
    ) as tags,
    r.style_group_id,
    r.color_name,
    r.ms as match_score,
    r.rts::real as rank_ts
  from ranked r
  order by
    r.match_count desc,
    r.phrase_in_order desc,
    r.rts desc nulls last,
    case when r.match_count = 1 then coalesce(r.only_token_idx, 999) else 0 end asc,
    r.ms desc,
    r.id desc
  limit lim;
end;
$func$;

comment on function public.search_products(text, int) is
  'OR token search: include if any word matches (ILIKE + per-token English FTS). Order: more words matched first, full query FTS rank, then single-token rows by word order (earlier query words first). Returns style_group_id and color_name so the app can show one card per style.';

grant execute on function public.search_products(text, int) to authenticated;
