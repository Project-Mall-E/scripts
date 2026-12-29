#!/usr/bin/env bash
# The shopping_for and size_preferences migration and its rollback, on a throwaway Postgres in Docker.
set -euo pipefail
sup="$(cd "$(dirname "$0")/.." && pwd)"
name="profile-sql-$$"
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:17-alpine >/dev/null
# The server restarts once while it sets up, so ask over TCP, which only the final one serves.
until docker exec "$name" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do sleep 1; done
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q "$@"; }

# What Supabase and the earlier migrations give: roles, auth, and a profiles table with its policies.
psql_ <<'SQL'
CREATE ROLE anon; CREATE ROLE authenticated; CREATE ROLE service_role;
CREATE SCHEMA auth;
CREATE TABLE auth.users (id uuid PRIMARY KEY, raw_user_meta_data jsonb);
CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE AS $$ SELECT nullif(current_setting('request.uid', true), '')::uuid $$;
CREATE FUNCTION auth.jwt() RETURNS jsonb LANGUAGE sql STABLE AS $$ SELECT '{}'::jsonb $$;
GRANT USAGE ON SCHEMA auth TO anon, authenticated;
CREATE TABLE public.profiles (
  id uuid PRIMARY KEY REFERENCES auth.users ON DELETE CASCADE,
  username text, first_name text, last_name text, avatar_url text,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_read ON public.profiles FOR SELECT TO authenticated USING (id = auth.uid());
CREATE POLICY own_update ON public.profiles FOR UPDATE TO authenticated USING (id = auth.uid()) WITH CHECK (id = auth.uid());
GRANT SELECT ON public.profiles TO authenticated;
SQL
psql_ < "$sup/migrations/20260327205927_public_profile_for_rpc.sql"
psql_ < "$sup/migrations/20261221090000_profiles_add_shopping_profile.sql"
psql_ < "$sup/migrations/20261223180000_profile_field_limits.sql"
psql_ <<'SQL'
INSERT INTO auth.users (id) SELECT ('00000000-0000-0000-0000-00000000000' || n)::uuid FROM generate_series(1, 4) n;
INSERT INTO public.profiles (id, username, gender_preference)
SELECT ('00000000-0000-0000-0000-00000000000' || n)::uuid, u, g
FROM (VALUES (1, 'ann', 'womens'), (2, 'bob', 'mens'), (3, 'cat', 'kids'), (4, 'dee', 'unisex')) v(n, u, g);
SQL
psql_ < "$sup/migrations/20261228180000_profiles_shopping_for_and_sizes.sql"
psql_ < "$sup/tests/shopping_for_and_sizes.sql" >/dev/null
# A second run changes nothing and does not fail.
out=$(psql_ < "$sup/migrations/20261228180000_profiles_shopping_for_and_sizes.sql" 2>&1) || { echo "$out" >&2; exit 1; }
grep -v NOTICE <<<"$out" || true

psql_ < "$sup/rollbacks/20261228180000_profiles_shopping_for_and_sizes.down.sql"
left=$(psql_ -t -A -c "SELECT (SELECT count(*) FROM information_schema.columns WHERE table_name = 'profiles' AND column_name IN ('shopping_for', 'size_preferences'))
  + (SELECT count(*) FROM pg_proc WHERE proname IN ('valid_size_preferences', 'sync_shopping_for_from_gender'))")
[ "$left" = 0 ] || { echo "rollback left $left objects" >&2; exit 1; }
psql_ -c "SET ROLE authenticated; SET request.uid = '00000000-0000-0000-0000-000000000001'; UPDATE public.profiles SET gender_preference = 'mens';"
echo "ALL PROFILE CHECKS PASSED"
