-- Tables for the favorite products and lists of an account: product_favorites, lists, list_items.
-- The same definition is in supabase/schemas/saved_items.sql.
-- Dry run (read only): no row means that none of the tables exists yet.
--   SELECT tablename FROM pg_tables
--   WHERE schemaname = 'public' AND tablename IN ('product_favorites', 'lists', 'list_items');
-- Rollback: supabase/rollbacks/20261229120000_saved_items.down.sql (it deletes the saved items)

create table if not exists public.product_favorites (
  user_id uuid not null default auth.uid() references public.profiles (id) on delete cascade,
  item_link text not null check (item_link <> '' and octet_length(item_link) <= 1024),
  item_name text not null check (char_length(item_name) <= 300),
  item_image_link text check (octet_length(item_image_link) <= 1024),
  store text not null check (char_length(store) <= 100),
  price_text text check (char_length(price_text) <= 50),
  created_at timestamptz not null default now(),
  primary key (user_id, item_link)
);

create table if not exists public.lists (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null default auth.uid() references public.profiles (id) on delete cascade,
  name text not null check (btrim(name) <> '' and char_length(name) <= 100),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists idx_lists_user on public.lists (user_id);

create table if not exists public.list_items (
  list_id uuid not null references public.lists (id) on delete cascade,
  item_link text not null check (item_link <> '' and octet_length(item_link) <= 1024),
  item_name text not null check (char_length(item_name) <= 300),
  item_image_link text check (octet_length(item_image_link) <= 1024),
  store text not null check (char_length(store) <= 100),
  price_text text check (char_length(price_text) <= 50),
  created_at timestamptz not null default now(),
  primary key (list_id, item_link)
);

drop trigger if exists trg_lists_set_updated_at on public.lists;
create trigger trg_lists_set_updated_at
  before update on public.lists
  for each row execute function public.set_updated_at();

-- Limits per account, so that one account cannot fill the database: 1000 favorites, 100 lists and
-- 2000 items over all lists. The check runs after the insert and counts only the rows that went in,
-- so a repeated save that inserts nothing is not refused at the limit. The lock makes two saves of
-- the same account count one after the other.
create or replace function public.check_saved_items_limit()
returns trigger
language plpgsql
set search_path = ''
as $body$
declare
  owner uuid;
  total bigint;
  max_rows integer;
begin
  if tg_table_name = 'list_items' then
    max_rows := 2000;
    for owner in
      select distinct l.user_id from added a join public.lists l on l.id = a.list_id order by 1
    loop
      perform pg_advisory_xact_lock(hashtextextended('saved_items:' || owner::text, 0));
      select count(*) into total
      from public.list_items i join public.lists l on l.id = i.list_id
      where l.user_id = owner;
      if total > max_rows then
        raise exception 'no more than % list items per account', max_rows using errcode = 'check_violation';
      end if;
    end loop;
  else
    max_rows := case tg_table_name when 'lists' then 100 else 1000 end;
    for owner in select distinct a.user_id from added a order by 1
    loop
      perform pg_advisory_xact_lock(hashtextextended('saved_items:' || owner::text, 0));
      execute format('select count(*) from public.%I where user_id = $1', tg_table_name)
        into total using owner;
      if total > max_rows then
        raise exception 'no more than % % per account', max_rows,
          case tg_table_name when 'lists' then 'lists' else 'favorites' end
          using errcode = 'check_violation';
      end if;
    end loop;
  end if;
  return null;
end;
$body$;

revoke execute on function public.check_saved_items_limit() from public, anon, authenticated;

drop trigger if exists trg_product_favorites_limit on public.product_favorites;
create trigger trg_product_favorites_limit
  after insert on public.product_favorites
  referencing new table as added
  for each statement execute function public.check_saved_items_limit();

drop trigger if exists trg_lists_limit on public.lists;
create trigger trg_lists_limit
  after insert on public.lists
  referencing new table as added
  for each statement execute function public.check_saved_items_limit();

drop trigger if exists trg_list_items_limit on public.list_items;
create trigger trg_list_items_limit
  after insert on public.list_items
  referencing new table as added
  for each statement execute function public.check_saved_items_limit();

-- Access: a signed-in user reaches only their own rows. A list item belongs to the owner of its list.
alter table public.product_favorites enable row level security;
alter table public.lists enable row level security;
alter table public.list_items enable row level security;

drop policy if exists product_favorites_own on public.product_favorites;
create policy product_favorites_own
  on public.product_favorites
  for all
  to authenticated
  using (user_id = (select auth.uid()))
  with check (user_id = (select auth.uid()));

drop policy if exists lists_own on public.lists;
create policy lists_own
  on public.lists
  for all
  to authenticated
  using (user_id = (select auth.uid()))
  with check (user_id = (select auth.uid()));

drop policy if exists list_items_own on public.list_items;
create policy list_items_own
  on public.list_items
  for all
  to authenticated
  using (exists (select 1 from public.lists l where l.id = list_id and l.user_id = (select auth.uid())))
  with check (exists (select 1 from public.lists l where l.id = list_id and l.user_id = (select auth.uid())));

revoke all on public.product_favorites, public.lists, public.list_items from anon, authenticated;
grant select, insert, update, delete on public.product_favorites, public.lists, public.list_items
  to authenticated;
grant all on public.product_favorites, public.lists, public.list_items to service_role;
