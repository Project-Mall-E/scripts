"""Tests for the search quality eval: recall@k, link matching, report, query file."""

import json
from pathlib import Path

import pytest

from get_store_url_and_tags.eval import search_eval
from get_store_url_and_tags.eval.search_eval import (
    DEFAULT_QUERIES,
    evaluate,
    format_report,
    normalize_link,
    recall_at_k,
)

A, B, C, D = (f"https://shop.example/p/{c}" for c in "abcd")


def test_recall_zero_partial_full():
    assert recall_at_k([A, B], [C, D]) == 0.0
    assert recall_at_k([A, B], [A, C]) == 0.5
    assert recall_at_k([A, B], [B, A, C]) == 1.0


def test_recall_only_counts_first_k():
    results = [C] * 3 + [A]
    assert recall_at_k([A], results, k=3) == 0.0
    assert recall_at_k([A], results, k=4) == 1.0


def test_recall_needs_expected():
    with pytest.raises(ValueError):
        recall_at_k([], [A])


def test_links_match_ignoring_query_slash_and_host_case():
    assert normalize_link("HTTPS://Shop.Example/p/a/?utm=1#x") == normalize_link(
        "http://shop.example/p/a"
    )
    assert normalize_link(A) != normalize_link(B)


def test_evaluate_means_per_query_and_skips_unlabelled():
    queries = [
        {"query": "one", "category": "x", "expected_links": [A, B]},
        {"query": "two", "category": "y", "expected_links": [C]},
        {"query": "three", "category": "y", "expected_links": []},
    ]
    served = {"one": [A, D], "two": [C]}
    report = evaluate(queries, lambda q, k: served[q])
    assert [r["recall"] for r in report["rows"]] == [0.5, 1.0]
    assert report["total"] == 0.75
    assert report["unlabelled"] == ["three"]
    assert "0.750" in format_report(report)
    assert "three" in format_report(report)


def test_evaluate_with_nothing_labelled():
    report = evaluate([{"query": "q", "expected_links": []}], lambda q, k: [])
    assert report["total"] is None
    assert "no labelled queries" in format_report(report)


def test_query_file_has_30_distinct_queries_covering_each_kind():
    data = json.loads(Path(DEFAULT_QUERIES).read_text())["queries"]
    assert len(data) == 30
    assert len({q["query"] for q in data}) == 30
    assert {q["category"] for q in data} >= {
        "single word",
        "colour + item",
        "gender",
        "material",
        "typo",
        "synonym",
    }
    assert {"hoodie", "green hoodie", "mens jeans", "linen", "cardign", "sweatshirt"} <= {
        q["query"] for q in data
    }


def test_main_calls_search_catalog_and_reports_recall(monkeypatch, tmp_path, capsys):
    calls = []

    def fake_request(url, headers, body):
        calls.append((url, body))
        return {"access_token": "t"} if "/auth/" in url else [{"item_link": A}]

    monkeypatch.setattr(search_eval, "_request", fake_request)
    for name in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SEARCH_EVAL_EMAIL", "SEARCH_EVAL_PASSWORD"):
        monkeypatch.setenv(name, "https://db.example")
    queries = tmp_path / "q.json"
    queries.write_text(json.dumps({"queries": [{"query": "shirt", "expected_links": [A, B]}]}))

    assert search_eval.main(["--queries", str(queries), "-k", "7"]) == 0
    assert calls[1] == (
        "https://db.example/rest/v1/rpc/search_catalog",
        {"q": "shirt", "page_size": 7},
    )
    assert "TOTAL recall@7: 0.500" in capsys.readouterr().out


def test_the_old_rpc_choice_is_gone():
    with pytest.raises(SystemExit):
        search_eval.main(["--rpc", "search_products"])
