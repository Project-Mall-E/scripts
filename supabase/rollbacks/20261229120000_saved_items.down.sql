-- Removes the tables of 20261229120000_saved_items.sql. This deletes every saved favorite and list:
-- copy the three tables first if app users have saved items.
drop table if exists public.list_items;
drop table if exists public.lists;
drop table if exists public.product_favorites;
drop function if exists public.check_saved_items_limit();
