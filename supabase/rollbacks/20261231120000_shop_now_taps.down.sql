-- Removes the objects of 20261231120000_shop_now_taps.sql. This deletes every count:
-- copy the table first if the counts must be kept.
drop function if exists public.count_shop_now_tap(text);
drop table if exists public.shop_now_taps;
