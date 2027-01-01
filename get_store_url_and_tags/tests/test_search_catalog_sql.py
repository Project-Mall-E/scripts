"""search_catalog: static checks on the SQL text, plus the SQL check script when Docker is available."""

import shutil
import subprocess
from pathlib import Path

import pytest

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


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker")
def test_sql_checks_pass_on_postgres():
    out = subprocess.run(
        ["bash", str(SUPABASE / "tests" / "run.sh")], capture_output=True, text=True, timeout=300
    )
    assert "ALL SEARCH CHECKS PASSED" in out.stdout, out.stdout + out.stderr


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker")
def test_last_seen_migration_and_rollback_round_trip():
    out = subprocess.run(
        ["bash", str(SUPABASE / "tests" / "last_seen_migration.sh")],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert "ROUND TRIP PASSED" in out.stdout, out.stdout + out.stderr


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker")
def test_clean_price_text_migration_and_rollback():
    out = subprocess.run(
        ["bash", str(SUPABASE / "tests" / "clean_price_text.sh")],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert "CLEAN PRICE TEXT MIGRATION PASSED" in out.stdout, out.stdout + out.stderr


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker")
def test_search_faster_migration_and_rollback_round_trip():
    out = subprocess.run(
        ["bash", str(SUPABASE / "tests" / "search_faster_migration.sh")],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert "SEARCH FASTER MIGRATION ROUND TRIP PASSED" in out.stdout, out.stdout + out.stderr


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker")
def test_carhartt_badge_images_migration_and_rollback():
    out = subprocess.run(
        ["bash", str(SUPABASE / "tests" / "carhartt_badge_images.sh")],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert "CARHARTT BADGE IMAGES MIGRATION PASSED" in out.stdout, out.stdout + out.stderr


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker")
def test_remove_old_search_functions_migration_and_rollback():
    out = subprocess.run(
        ["bash", str(SUPABASE / "tests" / "remove_old_search_functions.sh")],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert "REMOVE OLD SEARCH FUNCTIONS MIGRATION PASSED" in out.stdout, out.stdout + out.stderr


def test_schema_file_has_the_newest_products_function_of_the_migration():
    migration = (
        SUPABASE / "migrations" / "20261223140000_newest_products_by_store.sql"
    ).read_text()
    function = migration[migration.index("create or replace function") :]
    assert function in PRODUCTS.read_text()


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker")
def test_newest_products_by_store_migration_and_rollback():
    out = subprocess.run(
        ["bash", str(SUPABASE / "tests" / "newest_products_by_store.sh")],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert "NEWEST PRODUCTS BY STORE MIGRATION PASSED" in out.stdout, out.stdout + out.stderr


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


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker")
def test_shuffled_products_by_store_migration_and_rollback():
    out = subprocess.run(
        ["bash", str(SUPABASE / "tests" / "shuffled_products_by_store.sh")],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert "SHUFFLED PRODUCTS BY STORE MIGRATION PASSED" in out.stdout, out.stdout + out.stderr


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


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker")
def test_gender_facet_from_store_tags_migration_and_rollback():
    out = subprocess.run(
        ["bash", str(SUPABASE / "tests" / "gender_facet_from_store_tags.sh")],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert "GENDER FACET FROM STORE TAGS PASSED" in out.stdout, out.stdout + out.stderr


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker")
def test_remove_wrong_product_tags_migration_and_rollback():
    out = subprocess.run(
        ["bash", str(SUPABASE / "tests" / "remove_wrong_product_tags.sh")],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert "REMOVE WRONG PRODUCT TAGS PASSED" in out.stdout, out.stdout + out.stderr


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker")
def test_product_size_ranges_migration_and_rollback():
    out = subprocess.run(
        ["bash", str(SUPABASE / "tests" / "product_size_ranges.sh")],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert "PRODUCT SIZE RANGES PASSED" in out.stdout, out.stdout + out.stderr


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker")
def test_size_and_kids_search_filters_migration_and_rollback():
    out = subprocess.run(
        ["bash", str(SUPABASE / "tests" / "size_kids_search_filters.sh")],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert "SIZE AND KIDS SEARCH FILTERS PASSED" in out.stdout, out.stdout + out.stderr


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker")
def test_search_narrow_table_migration_and_rollback():
    out = subprocess.run(
        ["bash", str(SUPABASE / "tests" / "search_narrow_table.sh")],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert "SEARCH NARROW TABLE MIGRATION PASSED" in out.stdout, out.stdout + out.stderr


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker")
def test_feed_from_search_copy_migration_and_rollback():
    out = subprocess.run(
        ["bash", str(SUPABASE / "tests" / "feed_from_search_copy.sh")],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert "FEED FROM SEARCH COPY MIGRATION PASSED" in out.stdout, out.stdout + out.stderr
