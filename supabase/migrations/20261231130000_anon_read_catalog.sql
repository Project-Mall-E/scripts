-- Signed-out users (anon) can read the catalog: search, filter counts, the feed, store names and product sizes.
-- No write rights, and no access to profiles, favorites or lists. Safe to run twice.
-- Do not deploy during a scrape. Check: supabase/tests/anon_read_catalog.sh
-- Rollback: supabase/rollbacks/20261231130000_anon_read_catalog.down.sql
-- Dry run (read only): anon must have no rights yet, so both values are false. Then run this file in a
-- transaction that ends with an error, so nothing is kept.
--   select has_any_column_privilege('anon', 'public.products', 'select'),
--     has_any_column_privilege('anon', 'public.stores', 'select');

grant select (name, domain) on public.stores to anon;
drop policy if exists stores_select_anon on public.stores;
create policy stores_select_anon on public.stores for select to anon using (true);

-- anon reads only the columns that the app and the three functions read. products.raw stays closed.
-- The functions run with the rights of the caller, so anon needs these columns and the helper functions.
-- A migration that drops and recreates one of these functions must grant it to anon again.
grant select (id, store, item_name, item_image_link, item_image_links, item_link, price_text, price_amount,
  original_price_amount, on_sale, item_descriptions, color_name, style_group_id, sizes, size_ranges,
  facets, search_doc, last_seen_at) on public.products to anon;
grant select (id, name) on public.tags to anon;
grant select (product_id, tag_id) on public.product_tags to anon;
grant select (product_id, tags) on public.product_enrichment to anon;
grant select (term, expands_to) on public.search_synonyms to anon;

drop policy if exists products_select_anon on public.products;
create policy products_select_anon on public.products for select to anon using (true);
drop policy if exists tags_select_anon on public.tags;
create policy tags_select_anon on public.tags for select to anon using (true);
drop policy if exists product_tags_select_anon on public.product_tags;
create policy product_tags_select_anon on public.product_tags for select to anon using (true);
drop policy if exists product_enrichment_select_anon on public.product_enrichment;
create policy product_enrichment_select_anon on public.product_enrichment for select to anon using (true);
drop policy if exists search_synonyms_select_anon on public.search_synonyms;
create policy search_synonyms_select_anon on public.search_synonyms for select to anon using (true);

grant execute on function public.search_catalog(text, text[], text, text, text[], numeric, numeric, boolean, int, real, bigint, text[], text[], text[], jsonb, text, int) to anon;
grant execute on function public.search_catalog_facets(text, text[], text, text, text[], numeric, numeric, boolean, text[], text[], text[], jsonb, text) to anon;
grant execute on function public.shuffled_products_by_store(bigint, text[], text, text, text[], numeric, numeric, boolean, int, jsonb, int, text[], text[], text[], jsonb, text) to anon;
grant execute on function public.search_catalog_tsquery(text) to anon;
grant execute on function public.catalog_cutoff() to anon;
grant execute on function public.catalog_stale_days() to anon;
grant execute on function public.catalog_filter(text[], text[], text[], jsonb) to anon;
grant execute on function public.catalog_who_level(text[], public.catalog_filter) to anon;
grant execute on function public.catalog_range_level(text[], public.catalog_filter) to anon;
grant execute on function public.catalog_size_level(text[], public.catalog_filter) to anon;
grant execute on function public.catalog_match_level(text[], public.catalog_filter) to anon;

-- A feed call with list filters takes about 3 seconds, so the 3 seconds that Supabase gives anon is too short.
-- Signed-in users have 8 seconds.
alter role anon set statement_timeout = '6s';
notify pgrst, 'reload config';
