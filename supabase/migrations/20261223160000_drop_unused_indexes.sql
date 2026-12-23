-- Drop indexes that no query reads, so a save writes less. Safe to run twice.
-- The four products indexes had no reads on hosted. idx_product_tags_product repeats the first column of
-- the product_tags primary key, which serves the same lookups.
-- Each drop locks its table for a moment: do not run this during a scrape.
-- Rollback: rollbacks/20261223160000_drop_unused_indexes.down.sql

drop index if exists public.idx_products_search_vector;
drop index if exists public.idx_products_item_descriptions;
drop index if exists public.idx_products_style_group;
drop index if exists public.idx_products_item_name;
drop index if exists public.idx_product_tags_product;
