"""CLI and indexer tests. The extractors, ingest and queries are faked, so these tests only
check the wiring: argument parsing, symbol resolution, exit codes, output formats."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

from ripple import cli, indexer, queries
from ripple.model import CodeIndex, CoverageMap, FunctionInfo, History, ModuleInfo
from ripple.store import connect

FUNCTIONS = [
    "shop.money.round_money",
    "shop.orders.Order.charge",
    "shop.payments.PaymentProcessor._pay_card",
    "shop.payments.PaymentProcessor.charge",
    "shop.pricing.calculate_total",
]


def fake_resolve(conn, name):
    hits = [q for q in FUNCTIONS if q == name] or [q for q in FUNCTIONS if q.endswith("." + name)]
    return [{"qualname": q, "module": q.rsplit(".", 1)[0], "lineno": 1, "is_test": False} for q in sorted(hits)]


@pytest.fixture
def store(tmp_path):
    """A real (tiny) Relate store, so read-only opening works."""
    path = tmp_path / "ripple.rl"
    with connect(path) as conn:
        conn.execute("CREATE (:Repo {name: 'shop'})")
    return path


@pytest.fixture
def fake_queries(monkeypatch):
    calls = {}

    def record(name, result):
        def fn(conn, *args, **kwargs):
            calls[name] = (args, kwargs)
            return result

        monkeypatch.setattr(queries, name, fn)

    monkeypatch.setattr(queries, "resolve_symbol", fake_resolve)
    record(
        "impact",
        [
            {"qualname": "shop.pricing.calculate_total", "module": "shop.pricing", "depth": 1, "is_test": False},
            {"qualname": "shop.orders.Order.total", "module": "shop.orders", "depth": 2, "is_test": False},
            {"qualname": "tests.test_orders.test_total", "module": "tests.test_orders", "depth": 3, "is_test": True},
        ],
    )
    record(
        "tests_for",
        [
            {"test": "tests.test_payments.test_card", "module": "tests.test_payments", "static": False, "dynamic": True},
            {"test": "tests.test_pricing.test_total", "module": "tests.test_pricing", "static": True, "dynamic": True},
        ],
    )
    record(
        "reviewers",
        [
            {"author": "Alice", "email": "alice@shop.dev", "lines": 6, "share": 0.6, "last_date": "2026-01-02"},
            {"author": "Bob", "email": "bob@shop.dev", "lines": 4, "share": 0.4, "last_date": "2026-02-03"},
        ],
    )
    record("dead_code", [{"qualname": "shop.legacy.old_tax", "module": "shop.legacy", "last_author": "Dave", "last_date": "2025-06-01"}])
    record("untested", [{"qualname": "shop.inventory.restock", "module": "shop.inventory"}])
    record("import_cycles", [["shop.orders", "shop.payments"]])
    record("graph_stats", {"nodes": {"Function": 40, "Module": 9}, "relationships": {"CALLS": 55}})
    return calls


def run(capsys, *argv):
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


# ---------------------------------------------------------------- parsing


def test_help_and_usage_errors(capsys):
    assert run(capsys, "--help")[0] == 0
    code, _, err = run(capsys)  # no command
    assert code == 2 and "command" in err
    assert run(capsys, "impact")[0] == 2  # missing symbol
    assert run(capsys, "impact", "x", "--depth", "abc")[0] == 2


def test_global_options_before_or_after_command(store):
    parser = cli.build_parser()
    a = parser.parse_args(["--store", str(store), "--json", "impact", "round_money", "--depth", "3"])
    b = parser.parse_args(["impact", "round_money", "--json", "--store", str(store), "--depth", "3"])
    for args in (a, b):
        assert (args.store, args.json, args.symbol, args.depth) == (str(store), True, "round_money", 3)
    c = parser.parse_args(["index", "repo", "--no-coverage", "--python", "/usr/bin/python3"])
    assert (c.no_coverage, c.no_history, c.python) == (True, False, "/usr/bin/python3")


# ---------------------------------------------------------------- store errors


def test_missing_store_is_a_clear_error(tmp_path, capsys, fake_queries):
    missing = tmp_path / "nope.rl"
    for argv in (["impact", "round_money"], ["dead"], ["stats"], ["query", "RETURN 1"]):
        code, out, err = run(capsys, "--store", str(missing), *argv)
        assert code == 1
        assert out == ""
        assert "store not found" in err and "ripple demo" in err
    assert not missing.exists()  # read-only commands never create a store


def test_relate_error_is_reported(store, capsys, monkeypatch):
    import relate

    def boom(conn, name):
        raise relate.OperationalError("storage locked")

    monkeypatch.setattr(queries, "resolve_symbol", boom)
    code, _, err = run(capsys, "--store", str(store), "impact", "x")
    assert code == 1 and "storage locked" in err


# ---------------------------------------------------------------- symbol commands


def test_impact_resolves_short_name_and_groups_by_depth(store, capsys, fake_queries):
    code, out, err = run(capsys, "--store", str(store), "impact", "round_money", "--depth", "4")
    assert code == 0, err
    assert fake_queries["impact"] == (("shop.money.round_money",), {"max_depth": 4})
    assert "Impact of shop.money.round_money: 3 caller(s)" in out
    assert out.index("  1 (1)") < out.index("  2 (1)") < out.index("  3 (1)")
    assert "shop.orders.Order.total" in out


def test_unknown_symbol_exits_1(store, capsys, fake_queries):
    code, out, err = run(capsys, "--store", str(store), "tests", "does_not_exist")
    assert code == 1
    assert out == ""
    assert "no function matches 'does_not_exist'" in err


def test_ambiguous_symbol_exits_2_and_lists_candidates(store, capsys, fake_queries):
    code, out, err = run(capsys, "--store", str(store), "reviewers", "charge")
    assert code == 2
    assert "ambiguous" in err
    assert "shop.orders.Order.charge" in err and "shop.payments.PaymentProcessor.charge" in err
    assert "reviewers" not in fake_queries  # never ran the query


def test_ambiguous_symbol_json_payload(store, capsys, fake_queries):
    code, out, _ = run(capsys, "--store", str(store), "--json", "impact", "charge")
    assert code == 2
    payload = json.loads(out)
    assert payload["error"] == "ambiguous"
    assert payload["candidates"] == ["shop.orders.Order.charge", "shop.payments.PaymentProcessor.charge"]


def test_exact_qualname_wins_over_suffix_matches(store, capsys, fake_queries, monkeypatch):
    def resolve_both(conn, name):
        return [
            {"qualname": "shop.charge", "module": "shop", "lineno": 1, "is_test": False},
            {"qualname": "shop.orders.charge", "module": "shop.orders", "lineno": 1, "is_test": False},
        ]

    monkeypatch.setattr(queries, "resolve_symbol", resolve_both)
    code, _, _ = run(capsys, "--store", str(store), "impact", "shop.charge")
    assert code == 0
    assert fake_queries["impact"][0] == ("shop.charge",)


def test_tests_marks_dynamic_only(store, capsys, fake_queries):
    code, out, _ = run(capsys, "--store", str(store), "tests", "_pay_card")
    assert code == 0
    line = next(l for l in out.splitlines() if "test_card" in l)
    assert "dynamic only" in line
    other = next(l for l in out.splitlines() if "test_total" in l)
    assert "dynamic only" not in other


def test_json_output(store, capsys, fake_queries):
    code, out, _ = run(capsys, "--store", str(store), "--json", "reviewers", "calculate_total")
    assert code == 0
    data = json.loads(out)
    assert data["symbol"] == "shop.pricing.calculate_total"
    assert [r["author"] for r in data["reviewers"]] == ["Alice", "Bob"]

    code, out, _ = run(capsys, "--store", str(store), "cycles", "--json")
    assert json.loads(out) == {"cycles": [["shop.orders", "shop.payments"]]}


def test_human_tables(store, capsys, fake_queries):
    _, out, _ = run(capsys, "--store", str(store), "reviewers", "calculate_total")
    assert "AUTHOR" in out and "60%" in out and "40%" in out
    _, out, _ = run(capsys, "--store", str(store), "dead")
    assert "shop.legacy.old_tax" in out and "Dave" in out
    _, out, _ = run(capsys, "--store", str(store), "untested")
    assert "shop.inventory.restock" in out
    _, out, _ = run(capsys, "--store", str(store), "cycles")
    assert "shop.orders -> shop.payments -> shop.orders" in out
    _, out, _ = run(capsys, "--store", str(store), "stats")
    assert "49 nodes, 55 relationships" in out


def test_table_alignment():
    text = cli.table(["A", "LONGER"], [("xxxx", 1), ("y", None)], indent="")
    lines = text.splitlines()
    assert lines[0] == "A     LONGER"
    assert lines[1] == "xxxx  1"
    assert lines[2] == "y     -"


# ---------------------------------------------------------------- query


def test_query_passes_params_and_rejects_writes(store, capsys, monkeypatch):
    seen = {}

    def fake_run_cypher(conn, query, params=None, limit=200):
        seen.update(query=query, params=params, limit=limit)
        if "CREATE" in query:
            raise ValueError("write clauses are not allowed: CREATE")
        return [{"fn": "shop.money.round_money", "callers": 3}]

    monkeypatch.setattr(queries, "run_cypher", fake_run_cypher)
    code, out, _ = run(capsys, "--store", str(store), "query", "MATCH (f) RETURN f", "--params", '{"q": 1}', "--limit", "5")
    assert code == 0
    assert seen == {"query": "MATCH (f) RETURN f", "params": {"q": 1}, "limit": 5}
    assert "fn" in out and "shop.money.round_money" in out and "(1 row(s))" in out

    code, _, err = run(capsys, "--store", str(store), "query", "CREATE (n)")
    assert code == 1 and "not allowed" in err

    code, _, err = run(capsys, "--store", str(store), "query", "RETURN 1", "--params", "[1]")
    assert code == 1 and "JSON object" in err


# ---------------------------------------------------------------- index + indexer


@pytest.fixture
def fake_pipeline(monkeypatch):
    """Fake parse/history/coverage_map/ingest modules; records what write_graph received."""
    seen = {}
    index = CodeIndex(
        modules=[ModuleInfo("shop.money", "shop/money.py", False, 10)],
        functions=[FunctionInfo("shop.money.round_money", "round_money", "shop.money", None, 1, 3, False)],
    )

    def module(name, **attrs):
        mod = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(mod, k, v)
        monkeypatch.setitem(sys.modules, name, mod)

    def parse_repo(root):
        seen["parse_root"] = root
        return index

    def read_history(root, idx):
        seen["history"] = True
        return History()

    def measure_coverage(root, idx, python=None):
        seen["python"] = python
        return CoverageMap(passed=False)

    def write_graph(conn, *, repo_name, head_sha, index, history=None, coverage=None, clear=True):
        seen.update(repo_name=repo_name, head_sha=head_sha, index=index, history_arg=history, coverage_arg=coverage, clear=clear)
        conn.execute("CREATE (:Repo {name: $n})", {"n": repo_name})
        return {"nodes": {"Repo": 1, "Function": 1}, "relationships": {"CONTAINS": 1}}

    module("ripple.parse", parse_repo=parse_repo)
    module("ripple.history", read_history=read_history)
    module("ripple.coverage_map", measure_coverage=measure_coverage)
    module("ripple.ingest", write_graph=write_graph)
    return seen


def test_index_repo_without_git(tmp_path, fake_pipeline):
    repo = tmp_path / "myrepo"
    repo.mkdir()
    store = tmp_path / "s.rl"
    result = indexer.index_repo(repo, store, python="/x/python")
    assert result["repo"] == "myrepo"
    assert result["head_sha"] is None
    assert result["nodes"] == {"Repo": 1, "Function": 1}
    assert result["tests_passed"] is False
    assert "history" not in fake_pipeline  # not a git repo
    assert any("no git HEAD" in w for w in result["warnings"])
    assert fake_pipeline["python"] == "/x/python"
    assert fake_pipeline["clear"] is True and fake_pipeline["history_arg"] is None
    assert set(result["timings"]) >= {"parse", "coverage", "write", "total"}
    with connect(store, read_only=True) as conn:  # written and closed
        assert conn.execute("MATCH (r:Repo) RETURN r.name AS n").single()["n"] == "myrepo"


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_index_repo_reads_head_sha_and_history(tmp_path, fake_pipeline):
    repo = tmp_path / "gitrepo"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    subprocess.run(git + ["init", "-q"], check=True)
    (repo / "a.py").write_text("x = 1\n")
    subprocess.run(git + ["add", "a.py"], check=True)
    subprocess.run(git + ["commit", "-q", "-m", "init"], check=True)
    sha = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()

    result = indexer.index_repo(repo, tmp_path / "s.rl", coverage=False)
    assert result["head_sha"] == sha == fake_pipeline["head_sha"]
    assert fake_pipeline["history"] is True
    assert isinstance(fake_pipeline["history_arg"], History)
    assert fake_pipeline["coverage_arg"] is None and result["tests_passed"] is None


def test_index_repo_survives_failing_coverage(tmp_path, fake_pipeline, monkeypatch):
    def broken(root, idx, python=None):
        raise RuntimeError("pytest not found")

    monkeypatch.setattr(sys.modules["ripple.coverage_map"], "measure_coverage", broken)
    lines = []
    result = indexer.index_repo(tmp_path, tmp_path / "s.rl", history=False, progress=lines.append)
    assert result["tests_passed"] is None
    assert any("coverage failed: pytest not found" in w for w in result["warnings"])
    assert any("coverage failed" in l for l in lines)


def test_index_repo_missing_root(tmp_path, fake_pipeline):
    with pytest.raises(FileNotFoundError):
        indexer.index_repo(tmp_path / "missing", tmp_path / "s.rl")


def test_index_command(tmp_path, capsys, fake_pipeline):
    repo = tmp_path / "proj"
    repo.mkdir()
    store = tmp_path / "s.rl"
    code, out, err = run(capsys, "--store", str(store), "index", str(repo), "--no-history", "--python", "py3")
    assert code == 0
    assert "Indexed proj" in out and "tests FAILED" in out
    assert "parsing" in err  # progress goes to stderr only
    assert fake_pipeline["python"] == "py3"

    code, out, err = run(capsys, "--store", str(store), "--json", "index", str(repo), "--no-coverage")
    data = json.loads(out)
    assert data["repo"] == "proj" and data["relationships"] == {"CONTAINS": 1}

    code, _, err = run(capsys, "--store", str(store), "index", str(tmp_path / "missing"))
    assert code == 1 and "repo not found" in err


# ---------------------------------------------------------------- demo


def test_demo_flow(tmp_path, capsys, fake_queries, monkeypatch):
    built = {}

    def build_sample_repo(dest, *, overwrite=False):
        built.update(dest=dest, overwrite=overwrite)
        dest.mkdir(parents=True, exist_ok=True)
        return dest

    sample = types.ModuleType("ripple.sample")
    sample.build_sample_repo = build_sample_repo
    monkeypatch.setitem(sys.modules, "ripple.sample", sample)

    indexed = {}

    def fake_index(root, store=None, **kwargs):
        indexed.update(root=root, store=store)
        with connect(store) as conn:
            conn.execute("CREATE (:Repo {name: 'shop'})")
        return {
            "repo": "shop", "root": str(root), "store": str(store), "head_sha": "abc123",
            "nodes": {"Function": 40}, "relationships": {"CALLS": 55},
            "tests_passed": True, "warnings": [], "timings": {"total": 1.0},
        }

    monkeypatch.setattr(indexer, "index_repo", fake_index)
    store = tmp_path / "demo.rl"
    dest = tmp_path / "shop"
    tests_symbols = []
    real_tests_for = queries.tests_for

    def tracking_tests_for(conn, q, max_depth=6):
        tests_symbols.append(q)
        return real_tests_for(conn, q, max_depth=max_depth)

    monkeypatch.setattr(queries, "tests_for", tracking_tests_for)

    code, out, err = run(capsys, "--store", str(store), "demo", "--dest", str(dest))
    assert code == 0, err
    assert built == {"dest": dest, "overwrite": True}
    assert indexed == {"root": dest, "store": store}
    assert fake_queries["impact"][0] == ("shop.money.round_money",)
    assert tests_symbols == ["shop.payments.PaymentProcessor._pay_card", "shop.pricing.calculate_total"]
    assert fake_queries["reviewers"][0] == ("shop.pricing.calculate_total",)
    for marker in ("Q1.", "Q2.", "Q3.", "Q4.", "dynamic only", "Alice", "shop.legacy.old_tax",
                   "shop.inventory.restock", "shop.orders -> shop.payments", ".mcp.json", "query \"MATCH"):
        assert marker in out, marker

    code, out, _ = run(capsys, "--store", str(store), "--json", "demo", "--dest", str(dest))
    data = json.loads(out)
    assert set(data["answers"]) == {"impact", "tests_for", "reviewers", "dead_code", "untested", "import_cycles"}
    assert data["index"]["repo"] == "shop"


def test_demo_default_dest_is_under_repo_root():
    assert cli.DEMO_DEST == Path(cli.REPO_ROOT) / "tmp" / "shop"
