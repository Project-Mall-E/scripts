-- Creates the indexes again. Building them blocks writes to the table: do not run this during a scrape.

create index if not exists idx_products_search_vector on public.products using gin (search_vector);
create index if not exists idx_products_item_descriptions on public.products using gin (item_descriptions);
create index if not exists idx_products_style_group on public.products (style_group_id);
create index if not exists idx_products_item_name on public.products (lower(item_name) text_pattern_ops);
create index if not exists idx_product_tags_product on public.product_tags (product_id);
