"""Colour variants of one style share a style_group_id."""

from pathlib import Path

from get_store_url_and_tags.models import Product
from get_store_url_and_tags.scraping.scrapers.abercrombie import AbercrombieScraper
from get_store_url_and_tags.scraping.scrapers.american_eagle import AmericanEagleScraper
from get_store_url_and_tags.storage.common import item_to_dict

SUPABASE = Path(__file__).resolve().parents[2] / "supabase"
MIGRATION = SUPABASE / "migrations" / "20261220110000_style_group_id.sql"


def _product(store: str, name: str, link: str | None) -> Product:
    return Product(store=store, item_name=name, item_image_links=[], item_link=link, price="$10", tags=[])


def test_ae_colours_of_one_style_share_an_id_and_other_styles_differ() -> None:
    scraper = AmericanEagleScraper()
    base = "https://www.ae.com/us/en/p/men/hoodies/x/ae-hoodie/"
    red = scraper.style_group_id(_product("AmericanEagle", "Hoodie", base + "2171_5524_600"))
    navy = scraper.style_group_id(_product("AmericanEagle", "Hoodie", base + "2171_5524_410"))
    other = scraper.style_group_id(_product("AmericanEagle", "Hoodie", base + "2171_9999_410"))
    assert red == navy == "AmericanEagle:2171_5524"
    assert other == "AmericanEagle:2171_9999"


def test_ae_link_without_a_colour_part_falls_back_to_store_and_name() -> None:
    scraper = AmericanEagleScraper()
    got = scraper.style_group_id(_product("AmericanEagle", "AE  Hoodie", "https://www.ae.com/p/shirt-1"))
    assert got == "AmericanEagle:ae hoodie"


def test_default_rule_groups_same_store_and_name_ignoring_case_and_spacing() -> None:
    scraper = AbercrombieScraper()
    a = scraper.style_group_id(_product("Abercrombie", "Cargo  Pants", "https://a/1"))
    b = scraper.style_group_id(_product("Abercrombie", "cargo pants", "https://a/2"))
    c = scraper.style_group_id(_product("Abercrombie", "Cargo Shorts", "https://a/3"))
    assert a == b and a != c


def test_same_name_in_another_store_is_another_group() -> None:
    scraper = AbercrombieScraper()
    assert scraper.style_group_id(_product("A", "Tee", None)) != scraper.style_group_id(_product("B", "Tee", None))


def test_product_without_a_name_has_no_group() -> None:
    assert AbercrombieScraper().style_group_id(_product("A", "  ", None)) is None


def test_style_group_id_reaches_the_storage_payload() -> None:
    product = _product("A", "Tee", None)
    product.style_group_id = "A:tee"
    assert item_to_dict(product)["style_group_id"] == "A:tee"


def test_migration_and_schema_add_the_column_and_return_it_from_view_and_search() -> None:
    migration = MIGRATION.read_text()
    schema = (SUPABASE / "schemas" / "products.sql").read_text()
    assert "add column if not exists style_group_id text" in migration
    for sql in (migration, schema):
        assert "p ->> 'style_group_id'" in sql
        assert "  p.style_group_id," in sql
        assert "e.tags ->> 'colour_family'" in sql
    search = migration[migration.index("create function public.search_products") :]
    assert "style_group_id text," in search and "color_name text," in search
    assert "r.style_group_id," in search and "r.color_name," in search
    assert "grant execute on function public.search_products(text, int) to authenticated" in migration
