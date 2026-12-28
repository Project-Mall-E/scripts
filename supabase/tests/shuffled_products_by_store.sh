#!/usr/bin/env bash
# Round trip on a throwaway Postgres 17 in Docker (the hosted major version): schemas, rollback, migration
# (twice), behaviour checks, rollback. Needs docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
file=20261226130000_shuffled_products_by_store
name="shuffled-sql-$$"
trap 'docker rm -f -v "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:17-alpine >/dev/null
until docker exec "$name" pg_isready -U postgres >/dev/null 2>&1; do sleep 1; done
sleep 2
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
psql_ < "$here/stub_supabase.sql"
for f in users stores products; do psql_ < "$sup/schemas/$f.sql" 2>&1 | grep -v NOTICE || true; done
# Older migrations are checked on the state before the list filters.
psql_ -1 < "$sup/rollbacks/20261228120000_size_kids_search_filters.down.sql" 2>&1 | grep -v NOTICE || true
run() { psql_ < "$sup/$1" 2>&1 | grep -v NOTICE || true; }
exists="select count(*) from pg_proc where proname = 'shuffled_products_by_store'"
want() { [ "$(psql_ -A -c "$1")" = "$2" ] || { echo "FAILED: $3"; exit 1; }; }

run "rollbacks/$file.down.sql"
want "$exists" "0" "rollback removes the function"
run "migrations/$file.sql"
run "migrations/$file.sql"
want "$exists" "1" "migration adds the function"
psql_ < "$here/shuffled_products_by_store.sql" 2>&1 | grep -v NOTICE

run "rollbacks/$file.down.sql"
want "$exists" "0" "rollback removes the function"
echo "SHUFFLED PRODUCTS BY STORE MIGRATION PASSED"
