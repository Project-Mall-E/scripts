"""Measure precision and coverage of gender, kids section and size range on a hand-labelled set.

Read-only: it reads the listed products and calls the local model; it writes no database row.
Environment: SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY. Ollama must be running.

    python -m get_store_url_and_tags.eval.classifier_eval --rows rows.json --out answers.json

`--rows` keeps the database rows, so that two versions of the classifier get the same input.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from ..enrichment.ollama_client import DEFAULT_MODEL, OllamaClient, fetch_image_b64
from ..enrichment.runner import site_facts, tag_one

DEFAULT_SET = Path(__file__).with_name("classifier_set.json")
FIELDS = ("gender", "kids_section", "size_range")
_CHUNK = 40


def _accepted(label: object) -> list[str]:
    """The answers that count as right. A label is null, one value or a list of values."""
    if label is None:
        return []
    return [str(v) for v in label] if isinstance(label, list) else [str(label)]


def score(items: Sequence[dict], answers: dict[str, dict]) -> dict:
    """For each field: `precision` = right answers of all answers given; `coverage` = answered
    products of the products whose label is not null. None when there is nothing to count."""
    out = {}
    for name in FIELDS:
        given = right = labelled = covered = 0
        for item in items:
            accepted = _accepted(item.get(name))
            value = (answers.get(item["link"]) or {}).get(name)
            labelled += bool(accepted)
            if value is not None:
                given += 1
                right += value in accepted
                covered += bool(accepted)
        out[name] = {
            "right": right,
            "given": given,
            "covered": covered,
            "labelled": labelled,
            "precision": right / given if given else None,
            "coverage": covered / labelled if labelled else None,
        }
    return out


def format_scores(title: str, items: Sequence[dict], answers: dict[str, dict]) -> str:
    def cell(part: int, whole: int) -> str:
        return f"{100 * part / whole:.1f}% ({part}/{whole})" if whole else "-"

    cells = [
        f"{name}: precision {cell(s['right'], s['given'])}, "
        f"coverage {cell(s['covered'], s['labelled'])}"
        for name, s in score(items, answers).items()
    ]
    return f"{title} (n={len(items)}) | " + " | ".join(cells)


def report(items: Sequence[dict], answers: dict[str, dict]) -> str:
    lines = [format_scores("ALL", items, answers)]
    no_store = [i for i in items if not (answers.get(i["link"]) or {}).get("store_gender")]
    lines.append(format_scores("NO STORE GENDER", no_store, answers))
    for store in sorted({i["store"] for i in items}):
        lines.append(format_scores(store, [i for i in items if i["store"] == store], answers))
    seconds = [a["seconds"] for a in answers.values() if "seconds" in a]
    if seconds:
        failed = sum("error" in a for a in answers.values())
        lines.append(f"seconds per product {sum(seconds) / len(seconds):.2f}, failed {failed}")
    return "\n".join(lines)


def fetch_rows(links: list[str]) -> list[dict]:
    from ..storage.supabase_provider import SupabaseStorageProvider

    storage = SupabaseStorageProvider()
    storage.connect()
    rows: list[dict] = []
    columns = "id,store,item_name,item_link,description,color_name,material,item_image_links,tags"
    for start in range(0, len(links), _CHUNK):
        found = (
            storage._client.from_("products_with_tags")
            .select(columns)
            .in_("item_link", links[start : start + _CHUNK])
            .execute()
        )
        rows += storage._with_enrichment_hash([dict(r) for r in found.data or []])
    return rows


def classify(rows: list[dict], client: OllamaClient) -> dict[str, dict]:
    answers = {}
    for number, row in enumerate(rows, 1):
        facts = site_facts(row)
        start = time.monotonic()
        try:
            tags = tag_one(client, facts, fetch_image_b64)
            answer = {name: tags.get(name) for name in FIELDS}
        except Exception as exc:  # noqa: BLE001 - one bad product must not stop the measurement
            answer = {"error": str(exc)}
        answer["seconds"] = time.monotonic() - start
        answer["store_gender"] = any(
            t.lower() in ("womens", "mens", "kids", "unisex") for t in row.get("tags") or []
        )
        answers[row["item_link"]] = answer
        print(f"{number}/{len(rows)}", file=sys.stderr, flush=True)
    return answers


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--set", dest="labels", type=Path, default=DEFAULT_SET)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--rows", type=Path, help="read the rows from here, or save them here")
    parser.add_argument("--out", type=Path, help="save the model's answers here")
    parser.add_argument("--score-only", action="store_true", help="score the answers in --out")
    args = parser.parse_args(argv)

    items = json.loads(args.labels.read_text())["products"]
    if args.score_only:
        print(report(items, json.loads(args.out.read_text())))
        return 0
    if args.rows and args.rows.exists():
        rows = json.loads(args.rows.read_text())
    else:
        rows = fetch_rows([i["link"] for i in items])
        if args.rows:
            args.rows.write_text(json.dumps(rows))
    client = OllamaClient(model=args.model)
    if not client.is_up():
        raise SystemExit("Ollama is not running")
    print(f"{len(rows)} of {len(items)} labelled products found", file=sys.stderr)
    answers = classify(rows, client)
    if args.out:
        args.out.write_text(json.dumps(answers, indent=1))
    found = {row["item_link"] for row in rows}
    print(report([i for i in items if i["link"] in found], answers))
    return 0


if __name__ == "__main__":
    sys.exit(main())
