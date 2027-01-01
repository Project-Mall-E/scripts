"""The database build order, checked on the text. supabase/tests/check.sh runs the SQL on Postgres."""

import re
from pathlib import Path

SUPABASE = Path(__file__).resolve().parents[2] / "supabase"
# The schema files hold the result of the unlisted migrations up to here. List every later one.
LAST_HISTORIC_MIGRATION = "migrations/20261228180000_profiles_shopping_for_and_sizes.sql"


def test_readme_and_build_script_give_the_same_order():
    readme = (SUPABASE / "README.md").read_text()
    section = readme.split("## Build the whole database")[1].split("\n## ")[0]
    documented = re.findall(r"^\d+\. `([^`]+)`", section, re.MULTILINE)
    built = _build_order()
    assert documented == built
    assert all((SUPABASE / name).is_file() for name in built)


def _build_order():
    script = (SUPABASE / "tests" / "full_build.sh").read_text()
    return script.split("order=(\n")[1].split("\n)")[0].split()


def test_build_order_has_every_setup_file_and_every_new_migration():
    order = _build_order()
    setup = [f"schemas/{path.name}" for path in (SUPABASE / "schemas").glob("*.sql")]
    assert set(setup) <= set(order)
    new = [f"migrations/{path.name}" for path in (SUPABASE / "migrations").glob("*.sql")]
    assert [name for name in new if name > LAST_HISTORIC_MIGRATION and name not in order] == []


def test_every_sql_test_file_is_run_by_a_script():
    tests = SUPABASE / "tests"
    scripts = "".join(path.read_text() for path in tests.glob("*.sh"))
    unused = [p.name for p in tests.glob("*.sql") if f"$here/{p.name}" not in scripts]
    assert [name for name in unused if f"tests/{name}" not in scripts] == []


def test_saved_items_migration_matches_the_schema_file():
    def definition(name):
        text = (SUPABASE / name).read_text()
        return text[text.index("create table if not exists") :]

    assert definition("migrations/20261229120000_saved_items.sql") == definition(
        "schemas/saved_items.sql"
    )


