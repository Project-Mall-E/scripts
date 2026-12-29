#!/usr/bin/env bash
# Runs every SQL check in this directory, each on its own throwaway Postgres in Docker, and fails if
# one of them fails. This is the database job of CI. Needs docker, and nothing else: no secret.
set -uo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
failed=()
for t in "$here"/*.sh; do
  name="$(basename "$t")"
  [ "$name" = check.sh ] && continue
  echo "== $name"
  start=$SECONDS
  timeout 300 bash "$t" || failed+=("$name")
  echo "== $name took $((SECONDS - start))s"
done
if [ "${#failed[@]}" -gt 0 ]; then
  echo "FAILED SQL CHECKS: ${failed[*]}"
  exit 1
fi
echo "ALL SQL CHECKS PASSED"
