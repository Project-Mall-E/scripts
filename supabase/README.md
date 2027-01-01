# Supabase schema (mall-e scripts)

SQL lives under [`schemas/`](schemas/) for reference and diffs; use [`migrations/`](migrations/) for incremental changes on a live project (Supabase CLI or SQL editor).

## Build the whole database

This directory defines the whole database: the catalog, the profiles and the avatar storage. Add each new database file here. `mall-e-app` still has copies of its older files until they are removed there; change neither copy.

To build a new, empty database, run these files in this order:

1. `schemas/users.sql`
2. `schemas/stores.sql`
3. `schemas/products.sql`
4. `schemas/saved_items.sql`
5. `schemas/shop_now_taps.sql`
6. `migrations/20260327205909_profiles_username_unique_index.sql`
7. `migrations/20260327205916_profiles_add_avatar_url.sql`
8. `migrations/20260327205923_storage_avatars_bucket_and_policies.sql`
9. `migrations/20260327205927_public_profile_for_rpc.sql`
10. `migrations/20260327205931_move_pg_trgm_to_extensions_schema.sql`
11. `migrations/20260327211613_storage_avatars_public_select.sql`
12. `migrations/20260327211735_avatars_bucket_allow_heic.sql`
13. `migrations/20261221090000_profiles_add_shopping_profile.sql`
14. `migrations/20261223090000_limit_profile_and_avatar_access.sql`
15. `migrations/20261223180000_profile_field_limits.sql`
16. `migrations/20261223200000_limit_avatar_uploads_to_one_file.sql`
17. `migrations/20261228180000_profiles_shopping_for_and_sizes.sql`
18. `migrations/20261229120000_saved_items.sql`
19. `migrations/20261231120000_shop_now_taps.sql`
20. `migrations/20261231130000_anon_read_catalog.sql`
21. `migrations/20270101120000_faster_home_feed.sql`
22. `migrations/20270101160000_search_narrow_table.sql`
23. `migrations/20270101200000_feed_from_search_copy.sql`

- The schema files already hold the result of the catalog migrations, so those are not in the list.
- `migrations/20260327205929_fix_function_search_path_advisors.sql` is not in the list either. It changes `insert_product_from_json`, which no longer exists, and `schemas/stores.sql` already has its other change.
- `schemas/stores.sql` needs `profiles` from `users.sql`. `schemas/products.sql` needs `stores.sql`: it defines `set_updated_at` and `stores`. `schemas/saved_items.sql` needs `users.sql` and `stores.sql`. `schemas/shop_now_taps.sql` needs `products.sql`.
- A Supabase project already has the `auth`, `storage` and `extensions` schemas. On plain Postgres, first create the stand-ins that `tests/full_build.sh` uses (`tests/stub_supabase.sql` and the rights of the app roles).
- The list is for a new database only. The hosted database already has these changes. Its migration history has other version numbers than the file names, so compare migrations by name.

Check: `bash supabase/tests/full_build.sh` (needs Docker; it runs the list, then the files in `schemas/` a second time). Every pull request and every push to `main` runs all the SQL checks with `bash supabase/tests/check.sh` (the `database` job). Add each new migration to the list and to `tests/full_build.sh`. Profile columns and their rollback: `bash supabase/tests/shopping_for_and_sizes.sh`. The `delete-account` function is in `mall-e-app`.

## Tables

| Object | Purpose |
|--------|---------|
| `products`, `tags`, `product_tags` | Normalized catalog; a save makes `product_tags` equal to the tags of the product's category pages |
| `product_categories` | One row per product and category page it was seen on: `category_url`, `site_tags`, `first_seen`, `last_seen` |
| `products.last_seen_at` | Set by every upsert. The view and search hide rows older than `catalog_stale_days()` (default 30, setting `app.catalog_stale_days`); `hidden_product_counts()` (service role) counts them per store. Rollback: `rollbacks/` |
| `products_with_tags` | Read view (`security_invoker`); `tags` is the union of `product_tags` and the `site_tags` of category pages that are not old |
| `stores` | One row per supported store (`name` PK); same string as `products.store` / `config/stores.json` `name` |
| `store_favorites` | `(user_id, store_name)` — the stores a user follows; authenticated users manage their own rows |
| `product_favorites` | `(user_id, item_link)` — the favorite products of a user, with a small copy of each product |
| `lists`, `list_items` | The lists of a user and the products in them, keyed by `(list_id, item_link)` |
| `shop_now_taps` | "Shop now" taps, one row per UTC day and product, with no user data |

## Row level security

- **Catalog** (`products`, `tags`, `product_tags`, `products_with_tags`): `authenticated` may `SELECT` only (see `products.sql`).
- **Signed-out users** (`anon`): may run `search_catalog`, `search_catalog_facets` and `shuffled_products_by_store`, and read only the columns that they and the app need (not `products.raw`). No writes, and no access to `product_categories`, `product_images`, `products_with_tags`, profiles, favorites or lists.
- **`stores`**: `authenticated` may `SELECT` only; `anon` may read `name` and `domain`. Rows are inserted/updated by **`upsert_product_from_json`** (service role / `security definer`), not by clients.
- **`store_favorites`**: `authenticated` may `SELECT`, `INSERT`, `DELETE` only where `user_id = auth.uid()`.
- **`product_favorites`, `lists`, `list_items`**: `authenticated` may read and write only its own rows; a list item belongs to the owner of its list. `anon` has no access.
- **`shop_now_taps`**: no access for `anon` and `authenticated`. Both may run `count_shop_now_tap` (`security definer`), which adds to a count.

**Scraper:** use `SUPABASE_SERVICE_ROLE_KEY` on trusted runners only; it bypasses RLS and may call `upsert_product_from_json`.

**App:** use the anon or authenticated API key. End users insert/delete favorites with a signed-in session (`auth.uid()`). Do not ship the service role key in client apps.

## Favorites and lists

`user_id` defaults to `auth.uid()`, so the app does not send it. A saved product is named by `item_link`, with no foreign key to `products`: it stays when the catalog drops the product, and each row keeps `item_name`, `item_image_link`, `store` and `price_text` to show it. A change that rewrites `products.item_link` (as the Abercrombie merge did) must rewrite `item_link` in `product_favorites` and `list_items` too, and drop a row that would then be there twice.

Limits per account: 1000 favorites, 100 lists and 2000 items over all lists; a list name has 1 to 100 characters. A value over a limit fails with code `23514`. To save an item that may be there already, use an insert that ignores duplicates (`upsert` with `ignoreDuplicates: true`).

`migrations/20261229120000_saved_items.sql` adds the tables. Rollback: `rollbacks/` (it deletes the saved items). Check: `bash supabase/tests/saved_items.sh` (needs Docker).

## "Shop now" taps

`count_shop_now_tap(item_link)` adds one to the count of a product for today. Signed-in and signed-out callers may run it, and it returns nothing. The day is the UTC day of the database. The store name comes from the catalog. A link that is not in `products` adds nothing. A count stays when its product leaves the catalog. The table holds no user id, device id or IP address.

Taps for each store and month (SQL editor or service role key):

```sql
select date_trunc('month', day)::date as month, store, sum(taps) as taps
from public.shop_now_taps
group by 1, 2
order by 1, 2;
```

A caller can run the function many times, so these numbers are an estimate and not proof of sales.

`migrations/20261231120000_shop_now_taps.sql` adds this. Run the dry-run query in its header first. Rollback: `rollbacks/` (it deletes the counts). Check: `bash supabase/tests/shop_now_taps.sh` (needs Docker).

## RPC: `upsert_product_from_json(p jsonb)`

- Granted to **`service_role`** only for `execute`.
- On each successful upsert, if `p->>'store'` is non-empty after trim, ensures a row in **`public.stores`** (`on conflict` bumps `updated_at`).

## Example queries (authenticated client)

List stores:

```sql
select name, domain, homepage, created_at from public.stores order by name;
```

Current user’s favorites:

```sql
select store_name, created_at from public.store_favorites where user_id = auth.uid();
```

Products from favorite stores (after loading favorite names in the app):

```sql
select * from public.products_with_tags
where store = any (:favorite_store_names);
```

## Size, size range, kids section and gender lists

`search_catalog`, `search_catalog_facets` and `shuffled_products_by_store` also take these arguments. All have defaults, so a call without them behaves as before (`newest_products_by_store` does not have them).

| Argument | Type | Values |
|---|---|---|
| `genders` | `text[]` | `womens`, `mens`, `kids`, `unisex` |
| `kids_sections` | `text[]` | `girls`, `boys`, `toddler`, `baby` |
| `size_ranges` | `text[]` | `standard`, `plus`, `petite`, `tall`, `big-tall`, `maternity` |
| `sizes` | `jsonb` | `[{"section": "womens", "sizes": ["letter:m", "numeric:16"]}, {"section": "boys", "sizes": ["kids:8"]}]` |
| `match_mode` | `text` | `only` (default): a filter the user picks. `prefer`: a saved preference |

- A size is `system:value`, lower or upper case. Systems: `letter`, `numeric`, `waist` (`32` or `32x34`), `shoe-women`, `shoe-men`, `shoe-kids`, `kids`, `toddler`, `baby`, `one-size`. The facet counts give the values that exist. Sizes are not converted between systems.
- `section` is `womens`, `mens`, `girls`, `boys`, `toddler`, `baby` or `kids` (every child). Leave it out to match any product. A size counts only for a product of its section. Another section name is an error.
- `genders` and `kids_sections` are one filter: a product in any of them matches. So for a parent who shops for herself and a son, send `genders: ["womens"]`, `kids_sections: ["boys"]`, and leave `kids` out of `genders` (it means every child). The old `gender` argument is added to the lists when one is given.
- The three filters (who, size range, size) must all accept the product. An empty list is off. The first 50 entries of each list are used.
- `only`: only products known to match.
- `prefer`: products known to match come first, then products with no data; products known not to match are left out. `match_level` in each row is 0 (known) or 1 (no data).
  - Who: no data is a product with no gender, or a kids product with no section when a kids section is asked.
  - Size range: no data is a product with no range. A product with other ranges only is left out.
  - Size: a product is left out only if it is in an asked section, has a size in an asked system and none matches (sold out counts as no match). A bag, a one-size item, a shoe when only clothing sizes are sent, or a product of another section is "no data". Use `genders` to leave out other sections.
- Paging with `prefer`:
  - `search_catalog`: send `cursor_rank`, `cursor_id` and also `cursor_match` (the `match_level` of the last row).
  - `shuffled_products_by_store`: each cursor is `{"id", "floor", "match"}`. With `recent_pool`, known matches still come before products with no data.
  - A cursor without the match level is an error.
- `search_catalog_facets` also returns `size_range`, `size` (value `letter:m`) and `kids_section` rows. Each group is counted without its own filter; `gender` and `kids_section` are both counted without `genders` and `kids_sections`. In `prefer` mode the counts include the products with no data.
- `products.facets` holds `range:plus`, `size:letter:xl` (in stock or not known), `size:known`, `size:known:letter` (also when sold out) and `kids:girls` (from store tags).

`migrations/20261228120000_size_kids_search_filters.sql` adds this. Run the dry-run query in its header first, and do not deploy during a scrape. Rollback: `rollbacks/20261228120000_size_kids_search_filters.down.sql` (run it before the rollback of `20261227200000_product_size_ranges`). Check: `bash supabase/tests/size_kids_search_filters.sh` (needs Docker).

## Search

`search_catalog(q, stores, gender, category, colours, price_min, price_max, only_on_sale, page_size, cursor_rank, cursor_id)` returns one page, best match first. All words must match (`websearch_to_tsquery`), ranked by `ts_rank_cd` over `products.search_doc` (A: name, category; B: colours, material, pattern, search terms; C: description; D: store, brand). When fewer than 5 rows match, rows whose name is close to the query (trigram, typos like "hoody") are added after them. Next page: pass `rank` and `id` of the last row as `cursor_rank` and `cursor_id`. An empty query browses with the filters.

`search_catalog_facets(...)` takes the same query and filters and returns `(facet, value, n)` rows for filter chips (store, gender, category, colour, on_sale). Each group is counted without its own filter.

`search_doc` and `facets` are kept by triggers on `products` and `product_enrichment`. Synonyms live in `search_synonyms` (add rows for gaps). Only the first 50 entries of `stores` and of `colours` are used.

SQL checks: `bash supabase/tests/run.sh` (needs Docker). After a database change, run all the SQL checks with `bash supabase/tests/check.sh`; pytest does not run them.

An empty search reads only `idx_products_listing`, so it stays fast when the table rows are not in memory. A query that filters an empty search on a new column must add the column to that index. `migrations/20261222160000_search_catalog_faster.sql` adds it (do not deploy during a scrape, then run `vacuum (analyze) public.products;`). Rollback: `rollbacks/`. Check: `bash supabase/tests/search_faster_migration.sh`.

`migrations/20261223120000_remove_old_search_functions.sql` drops `search_products` and `insert_product_from_json` and adds the 50-entry limit. Before the deploy, make sure that no installed app version still calls `search_products`. Rollback: `rollbacks/`. Check: `bash supabase/tests/remove_old_search_functions.sh`.

`migrations/20261223130000_read_only_catalog_grants.sql` leaves `authenticated` with `SELECT` only on the catalog, removes all `anon` rights on it, closes the internal functions and turns off `pg_graphql`. New tables and sequences now give `anon` and `authenticated` nothing, so **each migration that adds a table (in this repo) must grant what the app needs**. Rollback: `rollbacks/`. Check: `bash supabase/tests/read_only_catalog_grants.sh`.

`newest_products_by_store(stores, gender, category, colours, price_min, price_max, only_on_sale, page_size, cursors)` returns the newest products of each store in one call, for Home and Explore. For each store, the rows and their order are those of `search_catalog` with an empty query, and the columns are the same (`rank` is 0). Rows come grouped by store.

- `stores`: null means every store in `stores`. At most 50 stores and 50 colours.
- `page_size`: rows **per store**, default 20, at most 100. The Supabase API also limits the rows of one response (1000 by default), so keep stores × `page_size` below that.
- `cursors`: JSON, store name to the `id` of the last row you got, for example `{"AloYoga": 1234}`. A store with no entry starts at its newest product. When a store returns no rows, leave it out of `stores` for the next page.

Migration: `migrations/20261223140000_newest_products_by_store.sql`. Rollback: `rollbacks/`. Check: `bash supabase/tests/newest_products_by_store.sh`.

`shuffled_products_by_store(seed, stores, gender, category, colours, price_min, price_max, only_on_sale, page_size, cursors, recent_pool)` is the feed call of the app. It takes the same filters and returns the same columns as `newest_products_by_store`, plus `pool_floor`. Each store's products come in an order made from `seed` and the product id: the same seed gives stable pages, a new seed gives different products.

- `recent_pool`: if set, the newest `recent_pool` matching products of each store come first, then the older ones, each part in seeded order.
- `cursors`: JSON, store name to the `id` and `pool_floor` of the last row you got, for example `{"AloYoga": {"id": 1234, "floor": 900}}`. Keep `seed` and the filters the same for the next page.

Migration: `migrations/20261226130000_shuffled_products_by_store.sql`. Rollback: `rollbacks/`. Check: `bash supabase/tests/shuffled_products_by_store.sh`.

Speed: a search and the filter counts scan `product_search`, a narrow copy of `products` (about 400 bytes for each product), and read `products` only for the rows that they return. A trigger keeps the copy current. Without it, the first search for a common word read thousands of wide rows from disk (`migrations/20270101160000_search_narrow_table.sql`, check: `bash supabase/tests/search_narrow_table.sh`).

Speed: the order comes from the seed, so the feed reads every matching row, from the narrow table `product_search`, and reads `products` by primary key only for the rows that it returns (`migrations/20270101200000_feed_from_search_copy.sql`, check: `bash supabase/tests/feed_from_search_copy.sh`). A filter on a new column must add the column to `product_search`. `products` is vacuumed at 5% dead rows, for the other reads of `idx_products_listing` (`migrations/20270101120000_faster_home_feed.sql`, check: `bash supabase/tests/faster_home_feed.sh`).

`migrations/20261223150000_one_write_per_saved_product.sql` makes a save write each product row at most once. A save that brings nothing new (the payload equals `products.raw`, or only lacks some of its tags and category pages) changes only `last_seen_at`, `updated_at` and, once in 7 days, `product_categories.last_seen`. So a column changed by hand or by a migration stays until the store's payload changes (set `raw = '{}'` to force a rewrite). Rollback: `rollbacks/`. Check: `bash supabase/tests/batch_upsert.sh`.

`migrations/20261223160000_drop_unused_indexes.sql` drops five indexes that no query needs, so a save writes less. Each drop locks its table for a moment: do not deploy during a scrape. Rollback: `rollbacks/`. Check: `bash supabase/tests/drop_unused_indexes.sh`.

`migrations/20261231130000_anon_read_catalog.sql` lets signed-out users read the catalog and gives `anon` a 6 second statement timeout. A migration that drops and recreates a search or feed function, or makes one read a new column, must grant it to `anon` too. Do not deploy during a scrape. Rollback: `rollbacks/`. Check: `bash supabase/tests/anon_read_catalog.sh` (needs Docker).

## Product tags follow the category pages

`sync_product_tags(product_id)` sets `product_tags` to the `site_tags` of the product's `product_categories` rows. A row does not count when its `last_seen` is more than `catalog_stale_days()` older than the product's newest row. A product whose rows give no tag keeps its tags. The save calls it after a write, and when it refreshes a page date.

`migrations/20261226220000_remove_wrong_product_tags.sql` adds this and repairs the saved rows. Run the scrape with the current tag rules first, then the dry-run query in the migration header, and do not deploy during a scrape. Removed and added tags are kept in `product_tags_repair_backup` (no API access; drop it once the repair is settled). Rollback: `rollbacks/20261226220000_remove_wrong_product_tags.down.sql`. Check: `bash supabase/tests/remove_wrong_product_tags.sh` (needs Docker).

## Gender filter

A product's `gender:` values in `products.facets` come from its store tags (`Womens`, `Mens`, `Kids`, `Unisex`). The local model's value is used only for a product with no such tag. A unisex product has `gender:womens`, `gender:mens` and `gender:unisex`, so it can have more than one value. `sync_product_tags` refreshes the values and writes the row only when they change.

`migrations/20261227170000_gender_facet_from_store_tags.sql` adds this and backfills the saved rows. Run the dry-run query in its header first, and do not deploy during a scrape. Rollback: `rollbacks/20261227170000_gender_facet_from_store_tags.down.sql`. Check: `bash supabase/tests/gender_facet_from_store_tags.sh` (needs Docker).

## One-time price text cleanup

`migrations/20261221190000_clean_price_text.sql` removes "Was" and "now" from `products.price_text`. It keeps the old and new text in `products_price_text_backup` (no API access; drop it once the cleanup is settled). Rollback: `rollbacks/20261221190000_clean_price_text.down.sql`. Check: `bash supabase/tests/clean_price_text.sh` (needs Docker).

## One-time merge of duplicate Abercrombie rows

`migrations/20261221200000_merge_duplicate_abercrombie_rows.sql` keeps one row for each pair of link path and `seq`, moves the copies' tags, category pages, photos and LLM tags to it, and deletes the copies. It deletes rows, so run the dry-run query in its header first and compare the counts. It copies every changed or deleted row to the `*_merge_backup*` tables (no API access; drop them once the merge is settled). Rollback: `rollbacks/20261221200000_merge_duplicate_abercrombie_rows.down.sql`. Check: `bash supabase/tests/merge_duplicate_abercrombie_rows.sh` (needs Docker).

## Size ranges and sizes

`products.size_ranges` holds zero or more of `standard`, `plus`, `petite`, `tall`, `big-tall`, `maternity`. No value means "not known", not `standard`. It is the union of the ranges of the current category pages (`product_categories.size_ranges`), the ranges in the product name and the ranges from the sizes in stock. A product that leaves a plus page loses the range once that page row is old, as for tags. `products.sizes` holds `{label, system, value, in_stock}` entries; a save without sizes keeps them. A combined label such as `XS/S` has one entry for each of its values, so two entries can share a label. The words and limits are in `get_store_url_and_tags/tagging/size_ranges.py`.

`migrations/20261227200000_product_size_ranges.sql` adds this, with no backfill. Run the dry-run query in its header first, and do not deploy during a scrape. Rollback: `rollbacks/20261227200000_product_size_ranges.down.sql`. Check: `bash supabase/tests/product_size_ranges.sh` (needs Docker).
