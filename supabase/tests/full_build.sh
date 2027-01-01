#!/usr/bin/env bash
# Builds the whole database on an empty Postgres 17 (the hosted major version) in the order of
# ../README.md, runs the files in ../schemas a second time, then uses the catalog, a profile and the avatar storage as the app does. Needs docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
name="full-build-sql-$$"
trap 'docker rm -f -v "$name" >/dev/null 2>&1 || true' EXIT

# The build order. It must be the list in ../README.md.
order=(
  schemas/users.sql
  schemas/stores.sql
  schemas/products.sql
  schemas/saved_items.sql
  schemas/shop_now_taps.sql
  migrations/20260327205909_profiles_username_unique_index.sql
  migrations/20260327205916_profiles_add_avatar_url.sql
  migrations/20260327205923_storage_avatars_bucket_and_policies.sql
  migrations/20260327205927_public_profile_for_rpc.sql
  migrations/20260327205931_move_pg_trgm_to_extensions_schema.sql
  migrations/20260327211613_storage_avatars_public_select.sql
  migrations/20260327211735_avatars_bucket_allow_heic.sql
  migrations/20261221090000_profiles_add_shopping_profile.sql
  migrations/20261223090000_limit_profile_and_avatar_access.sql
  migrations/20261223180000_profile_field_limits.sql
  migrations/20261223200000_limit_avatar_uploads_to_one_file.sql
  migrations/20261228180000_profiles_shopping_for_and_sizes.sql
  migrations/20261229120000_saved_items.sql
  migrations/20261231120000_shop_now_taps.sql
  migrations/20261231130000_anon_read_catalog.sql
  migrations/20270101120000_faster_home_feed.sql
  migrations/20270101160000_search_narrow_table.sql
  migrations/20270101200000_feed_from_search_copy.sql
)

docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:17-alpine >/dev/null
# -h: the server that runs during initdb listens on the socket only.
until docker exec "$name" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do sleep 1; done
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
# A failed file must fail the test.
apply() { local out; out="$(psql_ -1 < "$1" 2>&1)" || { echo "FAILED: $1"; echo "$out"; exit 1; }; }

# What a new Supabase project already has: the stub, rights for the app roles, and a search path
# that finds extensions (a second run of products.sql needs it for pg_trgm).
apply "$here/stub_supabase.sql"
psql_ <<'SQL'
alter role service_role bypassrls;
create schema extensions;
alter role postgres set search_path = "$user", public, extensions;
grant usage on schema public, auth, storage, extensions to anon, authenticated, service_role;
grant all on all tables in schema storage to anon, authenticated, service_role;
alter default privileges for role postgres in schema public grant all on tables to anon, authenticated, service_role;
alter default privileges for role postgres in schema public grant all on sequences to anon, authenticated, service_role;
alter default privileges for role postgres in schema public grant all on functions to anon, authenticated, service_role;
create or replace function auth.uid() returns uuid language sql stable
  as $$ select nullif(current_setting('request.uid', true), '')::uuid $$;
SQL
for f in "${order[@]}"; do apply "$sup/$f"; done
# A setup file looks safe to repeat, so run each one again and check what the app can still do.
for f in "${order[@]}"; do
  if [[ $f == schemas/* ]]; then apply "$sup/$f"; fi
done

psql_ >/dev/null <<'SQL'
insert into auth.users (id, raw_user_meta_data) values
  ('00000000-0000-0000-0000-000000000001', '{"username":"ann","first_name":"Ann"}'),
  ('00000000-0000-0000-0000-000000000002', '{"username":"bob"}');
set role service_role;
select public.upsert_product_from_json('{"store":"AE","item_name":"Linen Shirt","item_link":"https://x/1","price_amount":"30","tags":["Womens"]}');
reset role;

set role authenticated;
set request.uid = '00000000-0000-0000-0000-000000000001';
set request.jwt.claims = '{"iss":"http://project.test/auth/v1"}';
do $$
begin
  assert (select count(*) = 1 from public.search_catalog('shirt')), 'search';
  update public.profiles set username = 'ann2', first_name = 'A', last_name = 'B', updated_at = now(),
    avatar_url = 'http://project.test/storage/v1/object/public/avatars/00000000-0000-0000-0000-000000000001/avatar',
    onboarded_at = now(), gender_preference = 'womens', category_preferences = '{tops}', price_min = 1,
    price_max = 2, shopping_for = '{womens}', size_preferences = '{"womens":{"tops":["letter:m"]}}';
  assert (select username = 'ann2' from public.profiles), 'own profile only';
  begin
    update public.profiles set id = id;
    raise exception 'a signed-in user can change id';
  exception when insufficient_privilege then null;
  end;
  begin
    update public.profiles set created_at = now();
    raise exception 'a signed-in user can change created_at';
  exception when insufficient_privilege then null;
  end;
  insert into storage.objects (bucket_id, name) values ('avatars', '00000000-0000-0000-0000-000000000001/avatar');
  begin
    insert into storage.objects (bucket_id, name) values ('avatars', '00000000-0000-0000-0000-000000000002/avatar');
    raise exception 'wrote to the avatar folder of another user';
  exception when insufficient_privilege then null;
  end;
  insert into public.store_favorites (user_id, store_name) values ('00000000-0000-0000-0000-000000000001', 'AE');
  insert into public.product_favorites (item_link, item_name, store) values ('https://x/1', 'Linen Shirt', 'AE');
end $$;
reset role;
do $$
begin
  assert (select public and file_size_limit = 5242880 and 'image/heic' = any (allowed_mime_types)
    from storage.buckets where id = 'avatars'), 'avatars bucket';
  assert (select n.nspname = 'extensions' from pg_extension e join pg_namespace n on n.oid = e.extnamespace
    where e.extname = 'pg_trgm'), 'pg_trgm schema';
  assert (select proconfig is not null from pg_proc where oid = 'public.set_updated_at()'::regprocedure),
    'set_updated_at search_path';
end $$;
SQL
echo "FULL BUILD PASSED"
