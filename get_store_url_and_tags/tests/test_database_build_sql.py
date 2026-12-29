"""The database build order, and the profile checks, on a throwaway Postgres when Docker is available."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

SUPABASE = Path(__file__).resolve().parents[2] / "supabase"


def test_readme_and_build_script_give_the_same_order():
    readme = (SUPABASE / "README.md").read_text()
    section = readme.split("## Build the whole database")[1].split("\n## ")[0]
    documented = re.findall(r"^\d+\. `([^`]+)`", section, re.MULTILINE)
    script = (SUPABASE / "tests" / "full_build.sh").read_text()
    built = script.split("order=(\n")[1].split("\n)")[0].split()
    assert documented == built
    assert all((SUPABASE / name).is_file() for name in built)


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker")
@pytest.mark.parametrize(
    ("script", "passed"),
    [
        ("full_build.sh", "FULL BUILD PASSED"),
        ("shopping_for_and_sizes.sh", "ALL PROFILE CHECKS PASSED"),
    ],
)
def test_sql_script_passes_on_postgres(script, passed):
    out = subprocess.run(
        ["bash", str(SUPABASE / "tests" / script)], capture_output=True, text=True, timeout=300
    )
    assert passed in out.stdout, out.stdout + out.stderr
