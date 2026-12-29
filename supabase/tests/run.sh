#!/usr/bin/env bash
# Run the SQL checks on a throwaway Postgres 17 in Docker: schemas, then search_catalog.sql. Needs docker.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; sup="$here/.."
name="search-sql-$$"
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$name" -e POSTGRES_PASSWORD=x postgres:17-alpine >/dev/null
until docker exec "$name" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do sleep 1; done
psql_() { docker exec -i "$name" psql -U postgres -v ON_ERROR_STOP=1 -q -t "$@"; }
psql_ < "$here/stub_supabase.sql"
for f in users stores products; do psql_ < "$sup/schemas/$f.sql" 2>&1 | sed '/NOTICE/d'; done
psql_ < "$here/search_catalog.sql" 2>&1 | grep -v NOTICE
