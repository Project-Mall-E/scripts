-- One-time merge of the duplicate Abercrombie rows. Older scrapes saved one product colour once per category page,
-- because the link carried tracking parameters. One row stays for each pair of link path and `seq`, with the link
-- "path?seq=<value>". A row that has this link already stays; if there is none, the row seen last stays.
-- The kept row gets the tags, category pages, photos, newest last_seen_at and (when it has none) the LLM tag row
-- of its copies. Every changed or deleted row is copied first (tables *_merge_backup*, no API access; drop them
-- once the merge is settled). Rollback: supabase/rollbacks/. Stops if it would delete more than delete_limit rows.
--
-- Run this dry-run query first. It changes nothing and lists the rows to keep and to delete.
/*
-- dry-run:start
with a as (
  select id, item_link, last_seen_at,
    split_part(split_part(item_link, '#', 1), '?', 1)
      || coalesce('?seq=' || substring(split_part(item_link, '#', 1) from '[?&]seq=([^&]+)'), '') as new_link
  from public.products
  where store = 'Abercrombie'
),
r as (
  select *,
    first_value(id) over (partition by new_link order by (item_link = new_link) desc, last_seen_at desc, id desc) as keep_id,
    count(*) over (partition by new_link) as copies
  from a
)
select case when id = keep_id then 'keep' else 'delete' end as action, id, keep_id, item_link, new_link
from r
where copies > 1 or item_link <> new_link
order by new_link, action desc, id;
-- dry-run:end

For the counts only, replace the last "select ... order by" with:
  select count(*) filter (where id = keep_id) as keep, count(*) filter (where id <> keep_id) as delete
  from r where copies > 1 or item_link <> new_link;
*/

create table if not exists public.products_merge_backup_map (
  id bigint primary key,            -- a row that was changed or deleted
  keep_id bigint not null,          -- the row that holds its data now (itself for a kept row)
  merged_last_seen_at timestamptz not null, -- what the kept row got; a later value means a later scrape
  rolled_back_at timestamptz
);
create table if not exists public.products_merge_backup (like public.products);
create table if not exists public.product_tags_merge_backup (like public.product_tags);
create table if not exists public.product_categories_merge_backup (like public.product_categories);
create table if not exists public.product_images_merge_backup (like public.product_images);
create table if not exists public.product_enrichment_merge_backup (like public.product_enrichment);

-- The tables are in the exposed schema: no API role may read or write them.
do $$
declare
  t text;
begin
  foreach t in array array['products_merge_backup_map', 'products_merge_backup', 'product_tags_merge_backup',
    'product_categories_merge_backup', 'product_images_merge_backup', 'product_enrichment_merge_backup']
  loop
    execute format('alter table public.%I enable row level security', t);
    execute format('revoke all on public.%I from public, anon, authenticated', t);
  end loop;
end;
$$;

-- One block, so that any error undoes the whole merge, however the file is run.
do $$
declare
  delete_limit constant bigint := 15200; -- the hosted table held 15,190 Abercrombie rows on 2026-12-21
  to_delete bigint;
begin
  -- Reads go on; a scrape or a tagger run waits until the merge is done.
  lock table public.products, public.product_tags, public.product_categories, public.product_images,
    public.product_enrichment in share row exclusive mode;

  drop table if exists merge_plan;
  create temporary table merge_plan on commit drop as
  with a as (
    select id, item_link, last_seen_at,
      split_part(split_part(item_link, '#', 1), '?', 1)
        || coalesce('?seq=' || substring(split_part(item_link, '#', 1) from '[?&]seq=([^&]+)'), '') as new_link
    from public.products
    where store = 'Abercrombie'
  )
  select id, item_link, new_link,
    first_value(id) over (partition by new_link order by (item_link = new_link) desc, last_seen_at desc, id desc) as keep_id,
    max(last_seen_at) over (partition by new_link) as group_last_seen,
    count(*) over (partition by new_link) as copies
  from a;

  delete from merge_plan where copies = 1 and item_link = new_link;
  if not exists (select 1 from merge_plan) then
    raise notice 'merge duplicates: nothing to do';
    return;
  end if;

  select count(*) into to_delete from merge_plan where id <> keep_id;
  if to_delete > delete_limit then
    raise exception 'merge duplicates: % rows to delete is above the limit of %; nothing was changed', to_delete, delete_limit;
  end if;

  -- A second merge would overwrite the only copy of the rows from the first one.
  if exists (select 1 from public.products_merge_backup_map where rolled_back_at is null) then
    raise exception 'merge duplicates: the backup of an earlier merge is still there; nothing was changed';
  end if;
  delete from public.products_merge_backup_map;
  delete from public.products_merge_backup;
  delete from public.product_tags_merge_backup;
  delete from public.product_categories_merge_backup;
  delete from public.product_images_merge_backup;
  delete from public.product_enrichment_merge_backup;

  insert into public.products_merge_backup_map (id, keep_id, merged_last_seen_at)
  select id, keep_id, group_last_seen from merge_plan;
  insert into public.products_merge_backup select p.* from public.products p join merge_plan m on m.id = p.id;
  insert into public.product_tags_merge_backup
  select c.* from public.product_tags c join merge_plan m on m.id = c.product_id;
  insert into public.product_categories_merge_backup
  select c.* from public.product_categories c join merge_plan m on m.id = c.product_id;
  insert into public.product_images_merge_backup
  select c.* from public.product_images c join merge_plan m on m.id = c.product_id;
  insert into public.product_enrichment_merge_backup
  select c.* from public.product_enrichment c join merge_plan m on m.id = c.product_id;

  insert into public.product_tags (product_id, tag_id)
  select m.keep_id, c.tag_id
  from public.product_tags c join merge_plan m on m.id = c.product_id
  where m.id <> m.keep_id
  on conflict (product_id, tag_id) do nothing;

  insert into public.product_categories (product_id, category_url, site_tags, first_seen, last_seen)
  select m.keep_id, c.category_url,
    coalesce(array_agg(distinct t.tag) filter (where t.tag is not null), array[]::text[]),
    min(c.first_seen), max(c.last_seen)
  from public.product_categories c
  join merge_plan m on m.id = c.product_id
  left join lateral unnest(c.site_tags) as t (tag) on true
  group by m.keep_id, c.category_url
  on conflict (product_id, category_url) do update
    set site_tags = excluded.site_tags, first_seen = excluded.first_seen, last_seen = excluded.last_seen;

  -- A photo on the kept row stays as it is; between copies, the newest one gives the row.
  insert into public.product_images (product_id, url, view, width, position)
  select m.keep_id, c.url, c.view, c.width, c.position
  from public.product_images c
  join merge_plan m on m.id = c.product_id
  join public.products p on p.id = c.product_id
  where m.id <> m.keep_id
  order by p.last_seen_at desc, p.id desc
  on conflict (product_id, url) do nothing;

  -- One LLM tag row for each product: the kept row's own, else the newest of the copies.
  insert into public.product_enrichment
    (product_id, content_hash, tags, search_terms, enrichment_model, enrichment_version, enriched_at)
  select distinct on (m.keep_id)
    m.keep_id, c.content_hash, c.tags, c.search_terms, c.enrichment_model, c.enrichment_version, c.enriched_at
  from public.product_enrichment c join merge_plan m on m.id = c.product_id
  where m.id <> m.keep_id
  order by m.keep_id, c.enrichment_version desc, c.enriched_at desc, c.product_id desc
  on conflict (product_id) do nothing;

  delete from public.products p using merge_plan m where p.id = m.id and m.id <> m.keep_id;

  update public.products p
  set item_link = m.new_link, last_seen_at = m.group_last_seen
  from merge_plan m
  where p.id = m.id and m.id = m.keep_id;

  raise notice 'merge duplicates: deleted % rows', to_delete;
end;
$$;
