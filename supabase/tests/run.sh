#!/usr/bin/env bash
# Run the SQL checks on a throwaway Postgres 16 in Docker: schemas, then search_catalog.sql. Needs docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
name="search-sql-$$"
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:16-alpine >/dev/null
until docker exec "$name" pg_isready -U postgres >/dev/null 2>&1; do sleep 1; done
sleep 2
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
psql_ < "$here/stub_supabase.sql"
for f in users stores products; do psql_ < "$sup/schemas/$f.sql" 2>&1 | grep -v NOTICE || true; done
psql_ < "$here/search_catalog.sql" 2>&1 | grep -v NOTICE
