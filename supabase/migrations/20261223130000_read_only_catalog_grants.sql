-- The app roles get read-only access to the catalog, nothing on new tables, and no internal functions.
-- pg_graphql is turned off because nothing uses it. Safe to run twice.
-- Rollback: rollbacks/20261223130000_read_only_catalog_grants.down.sql

-- New tables and sequences give the app roles nothing. Each migration grants what the app needs.
alter default privileges for role postgres in schema public revoke all on tables from anon, authenticated;
alter default privileges for role postgres in schema public revoke all on sequences from anon, authenticated;

-- Catalog: signed-in users read, nobody else. Row level security does not control TRUNCATE, so revoke the table
-- rights themselves. Writes go through the service role.
revoke all on public.products, public.product_tags, public.product_categories, public.product_images, public.product_enrichment, public.tags, public.search_synonyms, public.products_with_tags
  from public, anon, authenticated;
grant select on public.products, public.product_tags, public.product_categories, public.product_images, public.product_enrichment, public.tags, public.search_synonyms, public.products_with_tags
  to authenticated;
revoke all on sequence public.products_id_seq, public.tags_id_seq from public, anon, authenticated;

-- Functions of triggers and generated columns. Only writers run them.
revoke execute on function public.products_search_vector_from_row(text, text[]) from public, anon, authenticated;
grant execute on function public.products_search_vector_from_row(text, text[]) to service_role;
revoke execute on function public.product_search_doc(public.products) from public, anon, authenticated;
grant execute on function public.product_search_doc(public.products) to service_role;
revoke execute on function public.product_search_facets(public.products) from public, anon, authenticated;
grant execute on function public.product_search_facets(public.products) to service_role;
revoke execute on function public.products_refresh_search() from public, anon, authenticated;
grant execute on function public.products_refresh_search() to service_role;
revoke execute on function public.product_enrichment_refresh_search() from public, anon, authenticated;
grant execute on function public.product_enrichment_refresh_search() to service_role;
revoke execute on function public.set_updated_at() from public, anon, authenticated;
grant execute on function public.set_updated_at() to service_role;

-- search_catalog runs with the rights of the caller, so signed-in users need its helpers.
revoke execute on function public.search_catalog_tsquery(text) from public, anon;
grant execute on function public.search_catalog_tsquery(text) to authenticated, service_role;
revoke execute on function public.catalog_cutoff() from public, anon;
grant execute on function public.catalog_cutoff() to authenticated, service_role;
revoke execute on function public.catalog_stale_days() from public, anon;
grant execute on function public.catalog_stale_days() to authenticated, service_role;

-- rls_auto_enable is an event trigger function made outside this repo; it is not on every database.
do $$
begin
  if to_regprocedure('public.rls_auto_enable()') is not null then
    revoke execute on function public.rls_auto_enable() from public, anon, authenticated;
  end if;
end
$$;

drop extension if exists pg_graphql;
