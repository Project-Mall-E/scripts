"""search_catalog: checks on the SQL text. supabase/tests/check.sh runs the SQL on Postgres."""

from pathlib import Path

SUPABASE = Path(__file__).resolve().parents[2] / "supabase"
MIGRATION = SUPABASE / "migrations" / "20261220120000_search_catalog.sql"
PRODUCTS = SUPABASE / "schemas" / "products.sql"


def test_weights_follow_the_ticket():
    sql = MIGRATION.read_text()
    for weight in ("'A'", "'B'", "'C'", "'D'"):
        assert "setweight(" in sql and weight in sql
    # name and category in A, description in C, store and brand in D
    assert (
        sql.index("p.item_name")
        < sql.index("'A')")
        < sql.index("p.description")
        < sql.index("'C')")
    )
    assert sql.index("coalesce(p.store, '')") > sql.index("'C')")


def test_query_uses_websearch_and_ts_rank_cd_with_trigram_fallback():
    sql = MIGRATION.read_text()
    assert "websearch_to_tsquery" in sql
    assert "ts_rank_cd" in sql
    assert "<% c.item_name" in sql


def test_indexes_exist():
    sql = MIGRATION.read_text()
    assert "using gin (search_doc)" in sql
    assert "using gin (facets)" in sql
    assert "(price_amount)" in sql


def test_functions_are_invoker_and_granted_to_authenticated_only():
    sql = MIGRATION.read_text()
    assert sql.count("security invoker") == 2
    assert "security definer" not in sql
    assert "from public, anon;" in sql
    assert "to authenticated;" in sql
    assert "to anon" not in sql


def test_schema_file_has_the_same_functions():
    schema = PRODUCTS.read_text()
    for name in (
        "search_catalog(",
        "search_catalog_facets(",
        "search_catalog_tsquery(",
        "product_search_doc(",
        "search_synonyms",
    ):
        assert name in schema
    assert "search_doc tsvector" in schema














def test_schema_file_has_the_newest_products_function_of_the_migration():
    migration = (
        SUPABASE / "migrations" / "20261223140000_newest_products_by_store.sql"
    ).read_text()
    function = migration[migration.index("create or replace function") :]
    assert function in PRODUCTS.read_text()




def test_schema_file_has_the_list_filter_functions_of_the_migration():
    migration = (
        SUPABASE / "migrations" / "20261228120000_size_kids_search_filters.sql"
    ).read_text()
    schema = PRODUCTS.read_text()
    for name, end_of in (
        ("catalog_filter(", "$filter$;"),
        ("catalog_who_level(", "$lvl$;"),
        ("catalog_range_level(", "$lvl$;"),
        ("catalog_size_level(", "$lvl$;"),
        ("catalog_match_level(", "$lvl$;"),
    ):
        start = migration.index(f"create or replace function public.{name}")
        assert migration[start : migration.index(end_of, start)] in schema
    search = (SUPABASE / "migrations" / "20270101160000_search_narrow_table.sql").read_text()
    for name in ("search_catalog(\n", "search_catalog_facets("):
        start = search.index(f"create or replace function public.{name}")
        assert search[start : search.index("$func$;", start)] in schema
    feed = (SUPABASE / "migrations" / "20270101200000_feed_from_search_copy.sql").read_text()
    start = feed.index("create or replace function public.shuffled_products_by_store(")
    assert feed[start : feed.index("$func$;", start)] in schema




def test_schema_file_has_the_tag_functions_of_the_migration():
    schema = PRODUCTS.read_text()
    for migration_name, start_of, end_of in (
        (
            "20261227200000_product_size_ranges",
            "upsert_product_from_json(p jsonb)",
            "\nrevoke ",
        ),
        (
            "20261227200000_product_size_ranges",
            "sync_product_tags(p_product_id bigint)",
            "$sync$;",
        ),
        (
            "20261228120000_size_kids_search_filters",
            "product_search_facets(p public.products)",
            "$f$;",
        ),
        ("20261227200000_product_size_ranges", "json_size_ranges(p jsonb)", "$f$;"),
        (
            "20261227200000_product_size_ranges",
            "sync_product_size_ranges(p_product_id bigint)",
            "$ranges$;",
        ),
    ):
        migration = (SUPABASE / "migrations" / f"{migration_name}.sql").read_text()
        start = migration.index(f"create or replace function public.{start_of}")
        end = migration.index(end_of, start)
        assert migration[start:end] in schema












