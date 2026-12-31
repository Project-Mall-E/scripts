-- Daily count of "Shop now" taps for each product. No user id, device id or IP address is kept.
-- A count has no foreign key to products, so it stays when the product leaves the catalog.
-- A caller can run the function many times, so a count is an estimate and not proof of sales.
-- The same definition is in supabase/schemas/shop_now_taps.sql.
-- Dry run (read only): two null values mean that neither object exists yet.
--   SELECT to_regclass('public.shop_now_taps'), to_regprocedure('public.count_shop_now_tap(text)');
-- Rollback: supabase/rollbacks/20261231120000_shop_now_taps.down.sql (it deletes the counts)

create table if not exists public.shop_now_taps (
  day date not null,
  item_link text not null,
  store text not null,
  taps bigint not null default 1 check (taps > 0),
  primary key (day, item_link)
);

-- No policy: the app roles reach no row. Only the function below writes for them.
alter table public.shop_now_taps enable row level security;
revoke all on public.shop_now_taps from public, anon, authenticated;
grant all on public.shop_now_taps to service_role;

-- A link that is not in the catalog selects no row, so it adds nothing.
create or replace function public.count_shop_now_tap(item_link text)
returns void
language sql
security definer
set search_path = ''
as $body$
  insert into public.shop_now_taps as t (day, item_link, store)
  select (now() at time zone 'utc')::date, p.item_link, p.store
  from public.products p
  where p.item_link = count_shop_now_tap.item_link
  on conflict (day, item_link) do update set taps = t.taps + 1;
$body$;

revoke all on function public.count_shop_now_tap(text) from public;
grant execute on function public.count_shop_now_tap(text) to anon, authenticated, service_role;
