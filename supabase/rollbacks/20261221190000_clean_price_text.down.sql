-- Rollback for 20261221190000_clean_price_text.sql: puts the old price_text back.
-- A row whose price_text changed after the migration (a later scrape) keeps its newer text.
-- The backup table stays, so this file can be run again.

update public.products p
set price_text = b.price_text
from public.products_price_text_backup b
where p.id = b.id
  and p.price_text is not distinct from b.new_price_text;
