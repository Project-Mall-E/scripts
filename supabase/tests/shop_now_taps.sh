#!/usr/bin/env bash
# The "Shop now" tap counts and their rollback, on a throwaway Postgres 17 in Docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
migration="$sup/migrations/20261231120000_shop_now_taps.sql"
name="shop-now-taps-sql-$$"
trap 'docker rm -f -v "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:17-alpine >/dev/null
# -h: the server that runs during initdb listens on the socket only.
until docker exec "$name" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do sleep 1; done
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
apply() { local out; out="$(psql_ -1 < "$1" 2>&1)" || { echo "FAILED: $1"; echo "$out"; exit 1; }; }

# The app roles get every right by default here, so the check shows what the migration takes away.
apply "$here/stub_supabase.sql"
psql_ <<'PSQL'
alter role service_role bypassrls;
create schema extensions;
alter role postgres set search_path = "$user", public, extensions;
grant usage on schema public, auth to anon, authenticated, service_role;
alter default privileges for role postgres in schema public grant all on tables to anon, authenticated, service_role;
alter default privileges for role postgres in schema public grant all on functions to anon, authenticated, service_role;
create or replace function auth.uid() returns uuid language sql stable
  as $$ select nullif(current_setting('request.uid', true), '')::uuid $$;
PSQL
for f in users stores products; do apply "$sup/schemas/$f.sql"; done

apply "$migration"
# A second run changes nothing and does not fail.
definition() { docker exec "$name" pg_dump -U postgres --schema-only --restrict-key=x postgres; }
before="$(definition)"
apply "$migration"
apply "$sup/schemas/shop_now_taps.sql"
[ "$(definition)" = "$before" ] || { echo "a second run changed the database"; exit 1; }

psql_ < "$here/shop_now_taps.sql" >/dev/null

# Two taps at the same time: the second one starts while the first is not yet committed.
tap="select public.count_shop_now_tap('https://shop/cap')"
psql_ >/dev/null <<PSQL &
begin;
set local role anon;
$tap;
select pg_sleep(3);
commit;
PSQL
first=$!
until [ "$(psql_ -A -c "select count(*) from pg_stat_activity where wait_event = 'PgSleep'")" = 1 ]; do sleep 0.1; done
psql_ -c "set role authenticated" -c "$tap" >/dev/null
wait "$first"
taps=$(psql_ -A -c "select taps from public.shop_now_taps where item_link = 'https://shop/cap'")
[ "$taps" = 2 ] || { echo "two taps at the same time counted $taps"; exit 1; }

apply "$sup/rollbacks/20261231120000_shop_now_taps.down.sql"
left=$(psql_ -A -c "select (select count(*) from pg_tables where tablename = 'shop_now_taps')
  + (select count(*) from pg_proc where proname = 'count_shop_now_tap')")
[ "$left" = 0 ] || { echo "rollback left $left objects"; exit 1; }
echo "ALL SHOP NOW TAP CHECKS PASSED"
