-- Takes the catalog away from signed-out users again (20261231130000_anon_read_catalog.sql). The app can then
-- show no product without a session. The count of "Shop now" taps stays open to anon.

drop policy if exists stores_select_anon on public.stores;
drop policy if exists products_select_anon on public.products;
drop policy if exists tags_select_anon on public.tags;
drop policy if exists product_tags_select_anon on public.product_tags;
drop policy if exists product_enrichment_select_anon on public.product_enrichment;
drop policy if exists search_synonyms_select_anon on public.search_synonyms;

-- A revoke on the table also removes the rights on its columns.
revoke select on public.stores, public.products, public.tags, public.product_tags, public.product_enrichment, public.search_synonyms
  from anon;

revoke execute on function public.search_catalog(text, text[], text, text, text[], numeric, numeric, boolean, int, real, bigint, text[], text[], text[], jsonb, text, int) from anon;
revoke execute on function public.search_catalog_facets(text, text[], text, text, text[], numeric, numeric, boolean, text[], text[], text[], jsonb, text) from anon;
revoke execute on function public.shuffled_products_by_store(bigint, text[], text, text, text[], numeric, numeric, boolean, int, jsonb, int, text[], text[], text[], jsonb, text) from anon;
revoke execute on function public.search_catalog_tsquery(text) from anon;
revoke execute on function public.catalog_cutoff() from anon;
revoke execute on function public.catalog_stale_days() from anon;
revoke execute on function public.catalog_filter(text[], text[], text[], jsonb) from anon;
revoke execute on function public.catalog_who_level(text[], public.catalog_filter) from anon;
revoke execute on function public.catalog_range_level(text[], public.catalog_filter) from anon;
revoke execute on function public.catalog_size_level(text[], public.catalog_filter) from anon;
revoke execute on function public.catalog_match_level(text[], public.catalog_filter) from anon;

-- The value that Supabase sets.
alter role anon set statement_timeout = '3s';
notify pgrst, 'reload config';
