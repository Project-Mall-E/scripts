-- Declarative schema: user profiles linked to auth.users (id = auth.users.id).

-- New tables and sequences give the app roles nothing. Each migration grants what the app needs.
alter default privileges for role postgres in schema public revoke all on tables from anon, authenticated;
alter default privileges for role postgres in schema public revoke all on sequences from anon, authenticated;

-- 1) profiles: id matches auth.users, cascade on delete
create table if not exists public.profiles (
  id uuid not null references auth.users on delete cascade,
  username text,
  first_name text,
  last_name text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (id)
);

comment on table public.profiles is 'User profile data; id is auth.users.id';

-- Optional: unique username for display/handles (add after RLS if you want)
-- create unique index profiles_username_key on public.profiles (lower(username));
-- alter table public.profiles add constraint profiles_username_key unique using index profiles_username_key;

-- 2) Create profile from auth.users insert; reads from raw_user_meta_data
-- The same definition is in mall-e-app (supabase/migrations), which also limits the columns of profiles.
-- Sign-up metadata is whatever the client sends. Fix bad values here, so they never stop a sign-up:
-- names are cut to length, and a username that breaks a rule or is in use is left empty.
create or replace function public.handle_new_user()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $body$
DECLARE
  new_username text := btrim(coalesce(new.raw_user_meta_data ->> 'username', ''));
  new_first_name text := left(coalesce(new.raw_user_meta_data ->> 'first_name', ''), 100);
  new_last_name text := left(coalesce(new.raw_user_meta_data ->> 'last_name', ''), 100);
BEGIN
  IF char_length(new_username) > 50
     OR new_username ~ '[\u0001-\u001F\u007F-\u00A0\u00AD\u034F\u061C\u115F\u1160\u1680\u17B4\u17B5\u180B-\u180F\u2000-\u200F\u2028-\u202F\u205F-\u206F\u2800\u3000\u3164\uFE00-\uFE0F\uFEFF\uFFA0\uFFF0-\uFFFB\U0001D173-\U0001D17A\U000E0000-\U000E0FFF]' THEN
    new_username := '';
  END IF;

  BEGIN
    INSERT INTO public.profiles (id, username, first_name, last_name, updated_at)
    VALUES (new.id, new_username, new_first_name, new_last_name, now());
  EXCEPTION WHEN unique_violation THEN
    -- The username is taken. A second profile for the same id fails here again, as it should.
    INSERT INTO public.profiles (id, username, first_name, last_name, updated_at)
    VALUES (new.id, '', new_first_name, new_last_name, now());
  END;
  RETURN new;
END;
$body$;

revoke execute on function public.handle_new_user() from public, anon, authenticated;

drop trigger if exists on_auth_user_created on auth.users;

create trigger on_auth_user_created
  after insert on auth.users
  for each row
  execute function public.handle_new_user();

-- 3) RLS
alter table public.profiles enable row level security;

drop policy if exists "Users can read own profile" on public.profiles;
create policy "Users can read own profile"
  on public.profiles
  for select
  to authenticated
  using (id = auth.uid());

drop policy if exists "Users can update own profile" on public.profiles;
create policy "Users can update own profile"
  on public.profiles
  for update
  to authenticated
  using (id = auth.uid())
  with check (id = auth.uid());

-- No insert from client: trigger does it. If you ever need client insert (e.g. backfill), restrict:
-- create policy "Users can insert own profile" on public.profiles for insert to authenticated with check (id = auth.uid());

-- 4) Privileges
revoke all on public.profiles from anon;
revoke all on public.profiles from authenticated;
grant select on public.profiles to authenticated;
-- Update only the columns the app writes, never id or created_at. Some of them are added by
-- mall-e-app migrations, so grant those that exist.
do $grant$
begin
  execute (
    select format('grant update (%s) on public.profiles to authenticated', string_agg(quote_ident(attname), ', '))
    from pg_attribute
    where attrelid = 'public.profiles'::regclass and not attisdropped
      and attname in ('username', 'first_name', 'last_name', 'avatar_url', 'updated_at', 'onboarded_at',
        'gender_preference', 'category_preferences', 'price_min', 'price_max', 'shopping_for',
        'size_preferences')
  );
end;
$grant$;
