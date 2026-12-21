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
GRANT_UPSERT = "grant execute on function public.upsert_product_from_json(jsonb) to service_role;"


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


NUMERIC_MIGRATION = SUPABASE / "migrations" / "20261219130000_store_numeric_prices.sql"


def test_numeric_price_migration_adds_columns_and_function_reads_them():
    sql = NUMERIC_MIGRATION.read_text()
    assert "add column if not exists original_price_amount numeric(12, 2)" in sql
    assert "add column if not exists currency text" in sql
    assert "p ->> 'original_price_amount'" in sql
    assert "p ->> 'price_amount'" in sql
    assert GRANT_UPSERT in sql


def test_schema_products_has_numeric_price_columns_and_fallback():
    sql = PRODUCTS.read_text()
    assert "original_price_amount numeric(12, 2)" in sql
    assert "p ->> 'original_price_amount'" in sql
    assert "Fallback for old clients" in sql


PDP_MIGRATION = SUPABASE / "migrations" / "20261219150000_product_page_facts.sql"
PDP_COLUMNS = (
    "description", "brand", "sku", "color_name", "material", "list_price", "sale_price",
    "in_stock", "pdp_fetched_at",
)


def test_product_page_migration_and_schema_add_columns_table_and_fill_them():
    migration = PDP_MIGRATION.read_text()
    schema = PRODUCTS.read_text()
    for column in PDP_COLUMNS:
        assert f"add column if not exists {column} " in migration
        assert f"p ->> '{column}'" in migration or column == "pdp_fetched_at"
        assert f"  {column} " in schema
        assert f"  p.{column}," in migration
        # the current view shows color_name as store value else LLM colour (see test_style_group)
        shown = "coalesce(p.color_name," if column == "color_name" else f"  p.{column},"
        assert shown in schema
    for sql in (migration, schema):
        assert "create table if not exists public.product_images" in sql
        assert "primary key (product_id, url)" in sql
        assert "insert into public.product_images (product_id, url, view, width, position)" in sql
        assert "enable row level security" in sql and "product_images_select_authenticated" in sql
        assert GRANT_UPSERT in sql
        assert "pdp_fetched_at" in sql and "v_has_pdp" in sql


def test_batch_function_is_service_role_only_in_schema_and_migration():
    revoke = "revoke execute on function public.upsert_products_from_json(jsonb[]) from public, anon, authenticated;"
    grant = "grant execute on function public.upsert_products_from_json(jsonb[]) to service_role;"
    migration = SUPABASE / "migrations" / "20261220140000_upsert_products_from_json.sql"
    for path in (migration, PRODUCTS):
        sql = path.read_text()
        assert revoke in sql, path
        assert grant in sql, path
