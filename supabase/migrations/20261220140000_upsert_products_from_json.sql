-- Save many products in one call. Loops over upsert_product_from_json, so the result is the same as one call
-- per product. One bad product fails the whole call (one transaction); the caller then retries one by one.
-- Rollback: supabase/rollbacks/20261220140000_upsert_products_from_json.down.sql

create or replace function public.upsert_products_from_json(p jsonb[])
returns bigint[]
language plpgsql
security definer
set search_path = public, pg_temp
as $body$
declare
  v_item jsonb;
  v_ids bigint[] := array[]::bigint[];
begin
  foreach v_item in array coalesce(p, array[]::jsonb[]) loop
    v_ids := v_ids || public.upsert_product_from_json(v_item);
  end loop;
  return v_ids;
end;
$body$;

revoke execute on function public.upsert_products_from_json(jsonb[]) from public, anon, authenticated;
grant execute on function public.upsert_products_from_json(jsonb[]) to service_role;
