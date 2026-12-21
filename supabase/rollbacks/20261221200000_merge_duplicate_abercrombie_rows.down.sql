-- Rollback for 20261221200000_merge_duplicate_abercrombie_rows.sql: puts the deleted rows back with the same ids and
-- returns the kept rows to their old link and data. A kept row that a later scrape saw keeps its newer data and
-- gets only its old link back. The backup tables stay. A second run does nothing.

do $$
declare
  cols text;
  backup_cols text;
begin
  if not exists (select 1 from public.products_merge_backup_map where rolled_back_at is null) then
    raise notice 'merge rollback: nothing to do';
    return;
  end if;

  lock table public.products, public.product_tags, public.product_categories, public.product_images,
    public.product_enrichment in share row exclusive mode;
  -- The restored rows keep their old updated_at.
  alter table public.products disable trigger trg_products_set_updated_at;

  -- 1) Take from the kept rows what came from their copies.
  delete from public.product_tags t
  using public.products_merge_backup_map m, public.product_tags_merge_backup b
  where m.id <> m.keep_id and b.product_id = m.id and t.product_id = m.keep_id and t.tag_id = b.tag_id
    and not exists (select 1 from public.product_tags_merge_backup o where o.product_id = m.keep_id and o.tag_id = b.tag_id);

  delete from public.product_images i
  using public.products_merge_backup_map m, public.product_images_merge_backup b
  where m.id <> m.keep_id and b.product_id = m.id and i.product_id = m.keep_id and i.url = b.url
    and not exists (select 1 from public.product_images_merge_backup o where o.product_id = m.keep_id and o.url = b.url);

  -- Category pages: a row seen again after the merge stays as the scrape left it.
  with merged as (
    select m.keep_id, b.category_url, max(b.last_seen) as last_seen
    from public.product_categories_merge_backup b
    join public.products_merge_backup_map m on m.id = b.product_id
    group by m.keep_id, b.category_url
  )
  delete from public.product_categories c
  using merged g
  where c.product_id = g.keep_id and c.category_url = g.category_url and c.last_seen <= g.last_seen;
  -- Step 3 puts the kept rows' own category pages back.

  delete from public.product_enrichment e
  using public.products_merge_backup_map m, public.product_enrichment_merge_backup b
  where m.id <> m.keep_id and b.product_id = m.id and e.product_id = m.keep_id
    and e.content_hash = b.content_hash and e.enriched_at = b.enriched_at
    and not exists (select 1 from public.product_enrichment_merge_backup o where o.product_id = m.keep_id);

  -- 2) The kept rows.
  select string_agg(quote_ident(a.attname), ', ' order by a.attnum),
         string_agg('b.' || quote_ident(a.attname), ', ' order by a.attnum)
  into cols, backup_cols
  from pg_attribute a
  join pg_attribute k on k.attrelid = 'public.products_merge_backup'::regclass and k.attname = a.attname and not k.attisdropped
  where a.attrelid = 'public.products'::regclass and a.attnum > 0 and not a.attisdropped
    and a.attgenerated = '' and a.attname <> 'id';

  -- Scraped after the merge: only the link goes back.
  update public.products p
  set item_link = b.item_link
  from public.products_merge_backup b, public.products_merge_backup_map m
  where b.id = p.id and m.id = p.id and m.keep_id = p.id and p.last_seen_at > m.merged_last_seen_at;

  execute format(
    'update public.products p set (%s) = (select %s from public.products_merge_backup b where b.id = p.id)
     from public.products_merge_backup_map m
     where m.id = p.id and m.keep_id = p.id and p.last_seen_at <= m.merged_last_seen_at', cols, backup_cols);

  -- 3) The deleted rows, then every row that pointed to a changed or deleted product.
  execute format(
    'insert into public.products (id, %s) overriding system value
     select b.id, %s from public.products_merge_backup b
     where not exists (select 1 from public.products p where p.id = b.id)', cols, backup_cols);

  insert into public.product_tags select * from public.product_tags_merge_backup on conflict do nothing;
  insert into public.product_categories select * from public.product_categories_merge_backup on conflict do nothing;
  insert into public.product_images select * from public.product_images_merge_backup on conflict do nothing;
  insert into public.product_enrichment select * from public.product_enrichment_merge_backup on conflict do nothing;

  alter table public.products enable trigger trg_products_set_updated_at;
  update public.products_merge_backup_map set rolled_back_at = now() where rolled_back_at is null;
end;
$$;
