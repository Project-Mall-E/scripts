-- Undo 20261223120000_remove_old_search_functions.sql: the catalog functions of 20261222160000, and the two
-- removed functions. Their grants are narrower than before the removal (no public or anon execute).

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
  facet_colours text[] := (select array_agg('colour:' || c) from unnest(colours) c);
begin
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

create or replace function public.search_products(q text, result_limit int default 80)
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

revoke execute on function public.search_products(text, int) from public, anon;
grant execute on function public.search_products(text, int) to authenticated;

create or replace function public.insert_product_from_json(p jsonb)
returns bigint
language plpgsql
set search_path to 'public', 'pg_catalog'
as $function$
declare
  v_product_id bigint;
  v_tag text;
  v_tag_id bigint;
  v_price_text text;
  v_price_numeric numeric(12,2);
begin
  -- Extract price text and attempt a conservative numeric parse (strip non-digits except dot)
  v_price_text := (p ->> 'price')::text;

  begin
    v_price_numeric := nullif(regexp_replace(v_price_text, '[^0-9\.]', '', 'g'), '')::numeric;
  exception when others then
    v_price_numeric := null;
  end;

  insert into public.products(store, item_name, item_image_link, item_link, price_text, price, raw)
  values (
    (p ->> 'store'),
    (p ->> 'item_name'),
    (p ->> 'item_image_link'),
    (p ->> 'item_link'),
    v_price_text,
    v_price_numeric,
    p
  )
  returning id into v_product_id;

  -- If tags array present, ensure tag rows exist and create join rows
  if (p -> 'tags') is not null then
    for v_tag in select jsonb_array_elements_text(p -> 'tags') loop
      -- Insert tag if does not exist
      insert into public.tags(name) values (v_tag)
      on conflict (name) do nothing;

      -- Get tag id
      select id into v_tag_id from public.tags where name = v_tag limit 1;

      -- Insert join row (ignore duplicates)
      begin
        insert into public.product_tags(product_id, tag_id)
        values (v_product_id, v_tag_id);
      exception when unique_violation then
        null;
      end;
    end loop;
  end if;

  return v_product_id;
end;
$function$;
revoke execute on function public.insert_product_from_json(jsonb) from public, anon, authenticated;
grant execute on function public.insert_product_from_json(jsonb) to service_role;
