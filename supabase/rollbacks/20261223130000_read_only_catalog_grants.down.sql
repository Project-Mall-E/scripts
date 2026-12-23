-- Gives back the rights that were there before 20261223130000_read_only_catalog_grants.sql. This opens TRUNCATE
-- to anon and authenticated again, so use it only to fix a broken app, and then grant less.

alter default privileges for role postgres in schema public grant all on tables to anon, authenticated;
alter default privileges for role postgres in schema public grant all on sequences to anon, authenticated;

grant all on public.products, public.product_tags, public.product_categories, public.product_images, public.tags, public.products_with_tags
  to anon, authenticated;
grant all on public.product_enrichment, public.search_synonyms to authenticated;
grant all on sequence public.products_id_seq, public.tags_id_seq to anon, authenticated;

grant execute on function public.products_search_vector_from_row(text, text[]) to public, anon, authenticated;
grant execute on function public.product_search_doc(public.products) to public, anon, authenticated;
grant execute on function public.product_search_facets(public.products) to public, anon, authenticated;
grant execute on function public.products_refresh_search() to public, anon, authenticated;
grant execute on function public.product_enrichment_refresh_search() to public, anon, authenticated;
grant execute on function public.set_updated_at() to public, anon, authenticated;
grant execute on function public.search_catalog_tsquery(text) to public, anon, authenticated;
grant execute on function public.catalog_cutoff() to public, anon, authenticated;
grant execute on function public.catalog_stale_days() to public, anon, authenticated;

do $$
begin
  if to_regprocedure('public.rls_auto_enable()') is not null then
    grant execute on function public.rls_auto_enable() to public, anon, authenticated;
  end if;
  if exists (select 1 from pg_available_extensions where name = 'pg_graphql') then
    create extension if not exists pg_graphql;
  end if;
end
$$;
