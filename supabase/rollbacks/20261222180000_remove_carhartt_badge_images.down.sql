-- Rollback for 20261222180000_remove_carhartt_badge_images.sql: puts the old image links back. A row whose
-- images changed after the fix (a later scrape) keeps its newer data. The backup table stays.

update public.products p
set item_image_link = b.old_link, item_image_links = b.old_links
from public.products_carhartt_image_backup b
where p.id = b.id
  and p.item_image_link is not distinct from b.new_link
  and p.item_image_links is not distinct from b.new_links;
