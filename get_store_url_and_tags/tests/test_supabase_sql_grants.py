"""Static checks on the Supabase SQL files (no database needed)."""

import re
from pathlib import Path

SUPABASE = Path(__file__).resolve().parents[2] / "supabase"
MIGRATION = SUPABASE / "migrations" / "20261219120000_lock_down_write_function.sql"
PRODUCTS = SUPABASE / "schemas" / "products.sql"
USERS = SUPABASE / "schemas" / "users.sql"

REVOKE_UPSERT = (
    "revoke execute on function public.upsert_product_from_json(jsonb) "
    "from public, anon, authenticated;"
)
GRANT_UPSERT = (
    "grant execute on function public.upsert_product_from_json(jsonb) to service_role;"
)


def test_migration_revokes_upsert_from_api_roles_and_grants_service_role():
    sql = MIGRATION.read_text()
    assert REVOKE_UPSERT in sql
    assert GRANT_UPSERT in sql
    assert sql.index(REVOKE_UPSERT) < sql.index(GRANT_UPSERT)


def test_migration_sets_fixed_search_path_on_upsert():
    sql = MIGRATION.read_text()
    assert (
        "alter function public.upsert_product_from_json(jsonb) "
        "set search_path = public, pg_temp;" in sql
    )


def test_schema_products_matches_migration():
    sql = PRODUCTS.read_text()
    assert REVOKE_UPSERT in sql
    assert GRANT_UPSERT in sql
    assert "set search_path = public, pg_temp" in sql


def test_schema_revokes_security_definer_trigger_function():
    revoke = "revoke execute on function public.handle_new_user() from public, anon, authenticated;"
    assert revoke in USERS.read_text()
    assert revoke in MIGRATION.read_text()


def test_every_security_definer_function_has_fixed_search_path():
    for path in SUPABASE.rglob("*.sql"):
        text = re.sub(r"--[^\n]*", "", path.read_text())
        count_def = len(re.findall(r"security definer", text))
        count_sp = len(re.findall(r"security definer\s*\n\s*set search_path", text))
        assert count_def == count_sp, path


def test_search_products_caps_length_and_tokens_and_escapes_wildcards():
    sql = MIGRATION.read_text()
    assert "left(coalesce(q, ''), 200)" in sql
    assert "[1:8]" in sql
    assert "'%', '\\%'" in sql
    assert "'_', '\\_'" in sql
    assert "'\\', '\\\\'" in sql
