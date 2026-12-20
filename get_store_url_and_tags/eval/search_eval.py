"""Measure search quality: recall@20 of the `search_products` RPC on a fixed query set.

Read-only. It signs in as a test user and calls the RPC the same way the app does.
Environment: SUPABASE_URL, SUPABASE_ANON_KEY, SEARCH_EVAL_EMAIL, SEARCH_EVAL_PASSWORD.

    python -m get_store_url_and_tags.eval.search_eval
    python -m get_store_url_and_tags.eval.search_eval --suggest "green hoodie"
    python -m get_store_url_and_tags.eval.search_eval --rpc search_catalog   # the ranked search; compare with the default
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_QUERIES = Path(__file__).with_name("search_queries.json")
DEFAULT_K = 20


def normalize_link(link: str) -> str:
    """Compare links without scheme, case of host, query string, fragment or trailing slash."""
    parts = urlsplit(link.strip())
    return f"{parts.netloc.lower()}{parts.path.rstrip('/')}"


def recall_at_k(expected: Sequence[str], results: Sequence[str], k: int = DEFAULT_K) -> float:
    """Share of expected links found in the first k results. Needs at least one expected link."""
    if not expected:
        raise ValueError("recall needs at least one expected link")
    wanted = {normalize_link(link) for link in expected}
    found = {normalize_link(link) for link in results[:k]}
    return len(wanted & found) / len(wanted)


def evaluate(
    queries: Sequence[dict],
    search: Callable[[str, int], list[str]],
    k: int = DEFAULT_K,
) -> dict:
    """Run every labelled query. Total recall is the mean of the per-query recall."""
    rows = []
    unlabelled = []
    for item in queries:
        expected = item.get("expected_links") or []
        if not expected:
            unlabelled.append(item["query"])
            continue
        results = search(item["query"], k)
        rows.append({"query": item["query"], "category": item.get("category", ""), "recall": recall_at_k(expected, results, k)})
    total = sum(r["recall"] for r in rows) / len(rows) if rows else None
    return {"k": k, "rows": rows, "total": total, "unlabelled": unlabelled}


def format_report(report: dict) -> str:
    k = report["k"]
    lines = [f"{'query':<28}{'category':<16}recall@{k}"]
    for row in report["rows"]:
        lines.append(f"{row['query']:<28}{row['category']:<16}{row['recall']:.2f}")
    if report["total"] is None:
        lines.append("TOTAL: no labelled queries")
    else:
        lines.append(f"TOTAL recall@{k}: {report['total']:.3f} over {len(report['rows'])} queries")
    if report["unlabelled"]:
        lines.append(f"Skipped {len(report['unlabelled'])} unlabelled queries (no expected_links): " + ", ".join(report["unlabelled"]))
    return "\n".join(lines)


def _request(url: str, headers: dict, body: dict) -> object:
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={**headers, "Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def make_searcher(rpc: str = "search_products") -> Callable[[str, int], list[dict]]:
    """Sign in as the test user and return a function that calls the RPC. Only POSTs to auth and rpc."""
    missing = [n for n in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SEARCH_EVAL_EMAIL", "SEARCH_EVAL_PASSWORD") if not os.environ.get(n)]
    if missing:
        raise SystemExit(f"Missing environment variables: {', '.join(missing)}")
    base = os.environ["SUPABASE_URL"].rstrip("/")
    anon = os.environ["SUPABASE_ANON_KEY"]
    auth = _request(
        f"{base}/auth/v1/token?grant_type=password",
        {"apikey": anon},
        {"email": os.environ["SEARCH_EVAL_EMAIL"], "password": os.environ["SEARCH_EVAL_PASSWORD"]},
    )
    headers = {"apikey": anon, "Authorization": f"Bearer {auth['access_token']}"}  # type: ignore[index]

    def search(q: str, limit: int) -> list[dict]:
        # search_catalog takes page_size; the old search_products takes result_limit.
        body = {"q": q, "page_size": limit} if rpc == "search_catalog" else {"q": q, "result_limit": limit}
        return _request(f"{base}/rest/v1/rpc/{rpc}", headers, body)  # type: ignore[return-value]

    return search


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--queries", type=Path, default=DEFAULT_QUERIES)
    parser.add_argument("-k", type=int, default=DEFAULT_K)
    parser.add_argument("--suggest", metavar="QUERY", help="print the top results for one query, to pick expected links by hand")
    parser.add_argument("--rpc", choices=["search_products", "search_catalog"], default="search_products", help="which function to measure")
    args = parser.parse_args(argv)

    search_rows = make_searcher(args.rpc)
    if args.suggest:
        for row in search_rows(args.suggest, args.k):
            print(f"{row.get('store', '')}\t{row.get('item_name', '')}\t{row.get('item_link', '')}")
        return 0

    queries = json.loads(args.queries.read_text())["queries"]
    report = evaluate(queries, lambda q, k: [r["item_link"] for r in search_rows(q, k)], args.k)
    print(format_report(report))
    return 0 if report["total"] is not None else 1


if __name__ == "__main__":
    sys.exit(main())
