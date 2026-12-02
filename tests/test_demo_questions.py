"""End to end: build the `shop` demo repo, index it into Relate, and check every demo
question against examples/shop_history/EXPECTED.md."""

import json
import re

import pytest

from ripple import queries
from ripple.indexer import index_repo
from ripple.sample import HISTORY_DIR, build_sample_repo
from ripple.store import connect

EXPECTED = json.loads(
    re.search(r"```json\n(.*?)\n```", (HISTORY_DIR / "EXPECTED.md").read_text(), re.S).group(1)
)


@pytest.fixture(scope="module")
def indexed(tmp_path_factory):
    base = tmp_path_factory.mktemp("demo")
    repo = build_sample_repo(base / "shop")
    store = base / "shop.rl"
    summary = index_repo(repo, store)
    return summary, store


@pytest.fixture
def conn(indexed):
    with connect(indexed[1], read_only=True) as c:
        yield c


def test_index_summary(indexed):
    summary, _ = indexed
    assert summary["head_sha"] == EXPECTED["head_sha"]
    assert summary["tests_passed"] is True
    assert not summary["warnings"]


def test_graph_counts(conn):
    stats = queries.graph_stats(conn)
    counts = EXPECTED["counts"]
    assert stats["nodes"]["Function"] == counts["functions"]
    assert stats["nodes"]["Class"] == counts["classes"]
    assert stats["nodes"]["Commit"] == counts["commits"]
    assert stats["nodes"]["Author"] == counts["authors"]
    assert stats["nodes"]["Module"] == counts["modules_py_files"]
    assert stats["relationships"]["CALLS"] == counts["calls"]
    assert stats["relationships"]["EXERCISES"] == counts["exercises"]
    assert stats["relationships"]["INHERITS"] == counts["inherits"]


def test_static_call_edges_match(conn):
    rows = conn.execute("MATCH (a:Function)-[:CALLS]->(b:Function) RETURN a.qualname AS a, b.qualname AS b").fetchall()
    actual = {(r["a"], r["b"]) for r in rows}
    expected = {(a, b) for a, callees in EXPECTED["calls"].items() for b in callees}
    assert actual == expected


def test_dynamic_coverage_edges_match(conn):
    rows = conn.execute(
        "MATCH (t:Function)-[:EXERCISES]->(f:Function) RETURN t.qualname AS t, f.qualname AS f"
    ).fetchall()
    actual = {(r["t"], r["f"]) for r in rows}
    expected = {(t, f) for t, fs in EXPECTED["exercises"].items() for f in fs}
    assert actual == expected


@pytest.mark.parametrize("symbol", sorted(EXPECTED["impact"]))
def test_q1_impact(conn, symbol):
    actual = [{"qualname": r["qualname"], "depth": r["depth"]} for r in queries.impact(conn, symbol)]
    assert actual == EXPECTED["impact"][symbol]


@pytest.mark.parametrize("symbol", sorted(EXPECTED["tests_for"]))
def test_q2_tests_for(conn, symbol):
    actual = [{"test": r["test"], "static": r["static"], "dynamic": r["dynamic"]} for r in queries.tests_for(conn, symbol)]
    assert actual == EXPECTED["tests_for"][symbol]


@pytest.mark.parametrize("symbol", sorted(EXPECTED["reviewers"]))
def test_q3_reviewers(conn, symbol):
    actual = queries.reviewers(conn, symbol)
    expected = EXPECTED["reviewers"][symbol]
    assert [(r["author"], r["email"], r["lines"], r["last_date"]) for r in actual] == [
        (r["author"], r["email"], r["lines"], r["last_date"]) for r in expected
    ]
    for a, e in zip(actual, expected):
        assert a["share"] == pytest.approx(e["share"], abs=0.01)


def test_q4_dead_code(conn):
    assert queries.dead_code(conn) == EXPECTED["dead_code_details"]


def test_q4_untested(conn):
    assert [r["qualname"] for r in queries.untested(conn)] == EXPECTED["untested"]


def test_q4_import_cycles(conn):
    assert queries.import_cycles(conn) == EXPECTED["import_cycles"]
