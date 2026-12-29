#!/usr/bin/env bash
# The favorites and lists tables and their rollback, on a throwaway Postgres 17 in Docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
migration="$sup/migrations/20261229120000_saved_items.sql"
name="saved-items-sql-$$"
trap 'docker rm -f -v "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:17-alpine >/dev/null
# -h: the server that runs during initdb listens on the socket only.
until docker exec "$name" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do sleep 1; done
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
apply() { local out; out="$(psql_ -1 < "$1" 2>&1)" || { echo "FAILED: $1"; echo "$out"; exit 1; }; }

# What a new Supabase project has, and the rights that users.sql then takes away for new tables.
apply "$here/stub_supabase.sql"
psql_ <<'PSQL'
alter role service_role bypassrls;
create schema extensions;
alter role postgres set search_path = "$user", public, extensions;
grant usage on schema public, auth to anon, authenticated, service_role;
alter default privileges for role postgres in schema public grant all on tables to anon, authenticated, service_role;
create or replace function auth.uid() returns uuid language sql stable
  as $$ select nullif(current_setting('request.uid', true), '')::uuid $$;
PSQL
for f in users stores products; do apply "$sup/schemas/$f.sql"; done
psql_ >/dev/null <<'PSQL'
insert into auth.users (id, raw_user_meta_data) values
  ('00000000-0000-0000-0000-000000000001', '{"username":"ann"}'),
  ('00000000-0000-0000-0000-000000000002', '{"username":"bob"}');
insert into public.stores (name) values ('AmericanEagle');
PSQL

apply "$migration"
# A second run changes nothing and does not fail.
definition() { docker exec "$name" pg_dump -U postgres --schema-only --restrict-key=x postgres; }
before="$(definition)"
apply "$migration"
apply "$sup/schemas/saved_items.sql"
[ "$(definition)" = "$before" ] || { echo "a second run changed the database"; exit 1; }

psql_ < "$here/saved_items.sql" >/dev/null

apply "$sup/rollbacks/20261229120000_saved_items.down.sql"
left=$(psql_ -A -c "select (select count(*) from pg_tables where tablename in ('product_favorites', 'lists', 'list_items'))
  + (select count(*) from pg_proc where proname = 'check_saved_items_limit')")
[ "$left" = 0 ] || { echo "rollback left $left objects"; exit 1; }
echo "ALL SAVED ITEM CHECKS PASSED"
