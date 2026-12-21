-- Rollback for 20261220140000_upsert_products_from_json.sql. Single-product saves are unaffected.

drop function if exists public.upsert_products_from_json(jsonb[]);
