-- Data fix: some Carhartt rows hold badge graphics ("UPF 50", "Light Rain") beside the product photo, and the
-- badge came first, so it became the main image. A product photo URL contains "$pdp-primary-image-static$".
-- This keeps only those URLs, in order, and makes the first one the main image. A row with no such URL is left
-- alone. The old and new values are copied to products_carhartt_image_backup (no API access; drop it once the
-- fix is settled). A second run changes nothing. Rollback: supabase/rollbacks/.

create table if not exists public.products_carhartt_image_backup (
  id bigint primary key,
  old_link text,
  old_links text[],
  new_link text not null,
  new_links text[] not null
);
-- The table is in the exposed schema: no API role may read or write it.
alter table public.products_carhartt_image_backup enable row level security;
revoke all on public.products_carhartt_image_backup from public, anon, authenticated;

with fixed as (
  select id, item_image_link, item_image_links,
    array(
      select l.url from unnest(item_image_links) with ordinality as l (url, position)
      where strpos(l.url, '$pdp-primary-image-static$') > 0
      order by l.position
    ) as photos
  from public.products
  where store = 'Carhartt'
  for update
),
saved as (
  insert into public.products_carhartt_image_backup (id, old_link, old_links, new_link, new_links)
  select id, item_image_link, item_image_links, photos[1], photos
  from fixed
  where cardinality(photos) > 0
    and (item_image_links is distinct from photos or item_image_link is distinct from photos[1])
  on conflict (id) do update
    set old_link = excluded.old_link, old_links = excluded.old_links,
        new_link = excluded.new_link, new_links = excluded.new_links
  returning id, new_link, new_links
)
update public.products p
set item_image_link = s.new_link, item_image_links = s.new_links
from saved s
where p.id = s.id;
