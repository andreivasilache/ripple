"""Ingest + queries on a hand-made mini "shop" graph."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
import relate

from ripple import queries
from ripple.ingest import write_graph
from ripple.model import (
    BlameEntry,
    CallEdge,
    ClassInfo,
    CodeIndex,
    CommitInfo,
    CoverageEdge,
    CoverageMap,
    FunctionInfo,
    History,
    ImportEdge,
    InheritsEdge,
    ModuleInfo,
)

UTC = timezone.utc
CET = timezone(timedelta(hours=1))

ROUND = "shop.money.round_money"
LINE = "shop.pricing.line_total"
CALC = "shop.pricing.calculate_total"
CART_TOTAL = "shop.cart.Cart.total"
CART_INIT = "shop.cart.Cart.__init__"
CHARGE = "shop.payments.PaymentProcessor.charge"
PAY_CARD = "shop.payments.PaymentProcessor._pay_card"
OLD = "shop.legacy.old_discount"
RECURSIVE = "shop.legacy.recursive_helper"
RESTOCK = "shop.inventory.restock"
MAIN = "shop.cli.main"
T_CALC = "tests.test_pricing.test_calculate_total"
T_CHARGE = "tests.test_payments.test_charge"


def _module(name: str, loc: int = 20) -> ModuleInfo:
    is_test = name.startswith("tests.")
    return ModuleInfo(name=name, path=name.replace(".", "/") + ".py", is_test=is_test, loc=loc)


def _fn(qualname: str, lineno: int, end_lineno: int, cls: str | None = None) -> FunctionInfo:
    module = cls.rsplit(".", 1)[0] if cls else qualname.rsplit(".", 1)[0]
    name = qualname.rsplit(".", 1)[1]
    is_test = name.startswith("test_")
    return FunctionInfo(qualname, name, module, cls, lineno, end_lineno, is_test)


def make_index() -> CodeIndex:
    modules = [
        _module(m)
        for m in [
            "shop.money",
            "shop.pricing",
            "shop.cart",
            "shop.payments",
            "shop.orders",
            "shop.legacy",
            "shop.inventory",
            "shop.cli",
            "tests.test_pricing",
            "tests.test_payments",
        ]
    ]
    classes = [
        ClassInfo("shop.cart.Cart", "Cart", "shop.cart", 1, 20),
        ClassInfo("shop.payments.PaymentProcessor", "PaymentProcessor", "shop.payments", 1, 30),
        ClassInfo("shop.payments.CardProcessor", "CardProcessor", "shop.payments", 32, 40),
    ]
    functions = [
        _fn(ROUND, 1, 3),
        _fn(LINE, 1, 5),
        _fn(CALC, 10, 20),
        _fn(CART_INIT, 2, 4, cls="shop.cart.Cart"),
        _fn(CART_TOTAL, 6, 10, cls="shop.cart.Cart"),
        _fn(CHARGE, 3, 10, cls="shop.payments.PaymentProcessor"),
        _fn(PAY_CARD, 12, 15, cls="shop.payments.PaymentProcessor"),
        _fn(OLD, 1, 3),
        _fn(RECURSIVE, 5, 8),
        _fn(RESTOCK, 1, 4),
        _fn(MAIN, 1, 6),
        _fn(T_CALC, 1, 4),
        _fn(T_CHARGE, 1, 4),
    ]
    imports = [
        ImportEdge("shop.orders", "shop.payments"),
        ImportEdge("shop.payments", "shop.orders"),
        ImportEdge("shop.payments", "shop.cart"),
        ImportEdge("shop.cart", "shop.orders"),
        ImportEdge("shop.cart", "shop.pricing"),
        ImportEdge("shop.pricing", "shop.money"),
        ImportEdge("tests.test_pricing", "shop.pricing"),
        ImportEdge("shop.pricing", "shop.vanished"),  # unknown module: dropped
    ]
    calls = [
        CallEdge(LINE, ROUND, 3),
        CallEdge(CALC, LINE, 12),
        CallEdge(CART_TOTAL, CALC, 7),
        CallEdge(CART_TOTAL, LINE, 8),  # shortcut: Cart.total is at depth 2 from round_money, not 3
        CallEdge(CHARGE, ROUND, 5),
        CallEdge(RECURSIVE, RECURSIVE, 7),  # self-recursion does not make it alive
        CallEdge(MAIN, RESTOCK, 3),
        CallEdge(MAIN, CART_TOTAL, 4),
        CallEdge(T_CALC, CALC, 2),
        CallEdge(T_CHARGE, CHARGE, 3),
        CallEdge(T_CHARGE, CHARGE, 4),  # duplicate: deduplicated
        CallEdge(MAIN, "shop.cli.helper_that_does_not_exist", 5),  # dropped
    ]
    inherits = [InheritsEdge("shop.payments.CardProcessor", "shop.payments.PaymentProcessor")]
    return CodeIndex(modules, classes, functions, imports, calls, inherits)


def make_history() -> History:
    commits = [
        CommitInfo("c0", "Dave", "dave@shop.dev", datetime(2025, 3, 1, 10, 0, tzinfo=UTC), "legacy",
                   ("shop/legacy.py",)),
        CommitInfo("c1", "alice", "alice@shop.dev", datetime(2026, 1, 5, 9, 0, tzinfo=UTC), "pricing",
                   ("shop/pricing.py", "shop/money.py", "shop/legacy.py")),
        # 00:30 at UTC+1 is still Jan 20 in UTC: dates are the author's local date.
        CommitInfo("c2", "Alice Smith", "alice@shop.dev", datetime(2026, 1, 21, 0, 30, tzinfo=CET), "fix",
                   ("shop/pricing.py",)),
        CommitInfo("c3", "Bob", "bob@shop.dev", datetime(2026, 2, 10, 15, 0, tzinfo=UTC), "discounts",
                   ("shop/pricing.py", "shop/gone.py")),
    ]
    blame = [
        BlameEntry(CALC, "c1", 5),
        BlameEntry(CALC, "c2", 2),
        BlameEntry(CALC, "c3", 4),
        BlameEntry(OLD, "c0", 3),
        BlameEntry(RECURSIVE, "c0", 2),
        BlameEntry(RECURSIVE, "c1", 1),
        BlameEntry("shop.gone.f", "c3", 9),  # unknown function: dropped
        BlameEntry(OLD, "deadbeef", 1),  # unknown commit: dropped
    ]
    return History(commits, blame)


def make_coverage() -> CoverageMap:
    return CoverageMap(
        edges=[
            CoverageEdge(T_CHARGE, CHARGE, 6),
            CoverageEdge(T_CHARGE, PAY_CARD, 3),  # getattr dispatch: invisible to the AST
            CoverageEdge(T_CHARGE, ROUND, 2),
            CoverageEdge(T_CALC, CALC, 9),
            CoverageEdge(T_CALC, "shop.nowhere.f", 1),  # dropped
        ]
    )


EXPECTED_STATS = {
    "nodes": {"Author": 3, "Class": 3, "Commit": 4, "Function": 13, "Module": 10, "Repo": 1},
    "relationships": {
        "AUTHORED_BY": 4,
        "BLAMED_TO": 6,
        "CALLS": 10,
        "CHANGED": 6,
        "CONTAINS": 10,
        "DEFINES": 16,
        "EXERCISES": 4,
        "HAS_METHOD": 4,
        "IMPORTS": 7,
        "INHERITS": 1,
    },
}


def ingest(conn, **kwargs):
    return write_graph(
        conn,
        repo_name="shop",
        head_sha="abc123",
        index=make_index(),
        history=make_history(),
        coverage=make_coverage(),
        **kwargs,
    )


@pytest.fixture
def conn():
    c = relate.connect(":memory:")
    ingest(c)
    yield c
    c.close()


# --- ingest ------------------------------------------------------------------------------


def test_write_graph_returns_counts():
    c = relate.connect(":memory:")
    assert ingest(c) == EXPECTED_STATS
    assert c.autocommit is True


def test_reingest_with_clear_is_idempotent(conn):
    assert ingest(conn, clear=True) == EXPECTED_STATS
    assert ingest(conn, clear=False) == EXPECTED_STATS  # MERGE: no duplicates either


def test_clear_removes_previous_repo(conn):
    stats = write_graph(conn, repo_name="other", head_sha=None, index=CodeIndex(modules=[_module("x")]))
    assert stats == {"nodes": {"Module": 1, "Repo": 1}, "relationships": {"CONTAINS": 1}}


def test_properties(conn):
    repo = conn.execute("MATCH (r:Repo) RETURN r.name AS name, r.head_sha AS sha, r.indexed_at AS at").single()
    assert (repo["name"], repo["sha"]) == ("shop", "abc123")
    assert isinstance(repo["at"], datetime) and repo["at"].tzinfo is not None

    f = conn.execute("MATCH (f:Function {qualname: $q}) RETURN f", {"q": CHARGE}).single()["f"]
    assert dict(f.items()) == {
        "qualname": CHARGE,
        "name": "charge",
        "module": "shop.payments",
        "lineno": 3,
        "end_lineno": 10,
        "is_test": False,
        "is_method": True,
    }
    m = conn.execute("MATCH (m:Module {name: 'tests.test_pricing'}) RETURN m").single()["m"]
    assert dict(m.items()) == {"name": "tests.test_pricing", "path": "tests/test_pricing.py", "is_test": True, "loc": 20}

    alice = conn.execute("MATCH (a:Author {email: 'alice@shop.dev'}) RETURN a.name AS name").single()
    assert alice["name"] == "Alice Smith"  # name from the most recent commit

    commit = conn.execute("MATCH (c:Commit {sha: 'c2'}) RETURN c.date AS date, c.message AS msg").single()
    assert commit["date"] == datetime(2026, 1, 21, 0, 30, tzinfo=CET)
    assert commit["msg"] == "fix"

    row = conn.execute(
        "MATCH (:Function {qualname: $a})-[c:CALLS]->(:Function {qualname: $b}) RETURN c.lineno AS l",
        {"a": T_CHARGE, "b": CHARGE},
    ).single()
    assert row["l"] == 3  # first lineno kept
    row = conn.execute(
        "MATCH (:Class {name: 'CardProcessor'})-[:INHERITS]->(p:Class) RETURN p.qualname AS q"
    ).single()
    assert row["q"] == "shop.payments.PaymentProcessor"


def test_schema_constraints_created(conn):
    rows = conn.execute("SHOW CONSTRAINTS").fetchall()
    keys = {(r["labelsOrTypes"][0], r["properties"][0]) for r in rows}
    assert {
        ("Module", "name"),
        ("Function", "qualname"),
        ("Class", "qualname"),
        ("Commit", "sha"),
        ("Author", "email"),
    } <= keys


def test_write_to_file_then_read_only(tmp_path):
    path = tmp_path / "shop.rl"
    with relate.connect(str(path)) as c:
        ingest(c)
    with relate.connect(str(path), read_only=True) as c:
        assert queries.graph_stats(c) == EXPECTED_STATS
        assert [r["qualname"] for r in queries.impact(c, ROUND, max_depth=1)] == [CHARGE, LINE]
        assert queries.run_cypher(c, "MATCH (r:Repo) RETURN r.name AS name") == [{"name": "shop"}]


def test_write_graph_rolls_back_on_error():
    c = relate.connect(":memory:")
    ingest(c)
    bad = CodeIndex(modules=[ModuleInfo("x", "x.py", False, object())])  # unbindable parameter
    with pytest.raises(Exception):
        write_graph(c, repo_name="shop", head_sha="zzz", index=bad)
    assert c.autocommit is True
    assert queries.graph_stats(c) == EXPECTED_STATS


def test_ingest_without_history_or_coverage():
    c = relate.connect(":memory:")
    stats = write_graph(c, repo_name="shop", head_sha=None, index=make_index())
    assert "Commit" not in stats["nodes"] and "EXERCISES" not in stats["relationships"]
    assert queries.reviewers(c, CALC) == []
    dead = {r["qualname"]: r for r in queries.dead_code(c)}
    assert dead[OLD] == {"qualname": OLD, "module": "shop.legacy", "last_author": None, "last_date": None}
    assert PAY_CARD in dead  # without coverage, getattr dispatch looks dead


def test_ingest_scales_to_thousands_of_functions():
    n = 3000
    index = CodeIndex(
        modules=[_module(f"pkg.m{i}") for i in range(30)],
        functions=[_fn(f"pkg.m{i % 30}.f{i}", 1, 2) for i in range(n)],
        calls=[CallEdge(f"pkg.m{i % 30}.f{i}", f"pkg.m{(i + 1) % 30}.f{i + 1}", 1) for i in range(n - 1)],
    )
    c = relate.connect(":memory:")
    stats = write_graph(c, repo_name="big", head_sha=None, index=index)
    assert stats["nodes"]["Function"] == n
    assert stats["relationships"]["CALLS"] == n - 1
    assert len(queries.impact(c, f"pkg.m{(n - 1) % 30}.f{n - 1}", max_depth=20)) == 20


# --- queries -----------------------------------------------------------------------------


def test_resolve_symbol(conn):
    assert queries.resolve_symbol(conn, CALC) == [
        {"qualname": CALC, "module": "shop.pricing", "lineno": 10, "is_test": False}
    ]
    assert [r["qualname"] for r in queries.resolve_symbol(conn, "calculate_total")] == [CALC]
    assert [r["qualname"] for r in queries.resolve_symbol(conn, "pricing.calculate_total")] == [CALC]
    assert [r["qualname"] for r in queries.resolve_symbol(conn, "PaymentProcessor.charge")] == [CHARGE]
    assert [r["qualname"] for r in queries.resolve_symbol(conn, "total")] == [CART_TOTAL]
    assert queries.resolve_symbol(conn, "culate_total") == []  # suffix must start at a dot
    assert queries.resolve_symbol(conn, "nope") == []
    assert queries.resolve_symbol(conn, "") == []


def test_resolve_symbol_multiple_matches_sorted():
    c = relate.connect(":memory:")
    index = CodeIndex(
        modules=[_module("b"), _module("a")],
        functions=[_fn("b.run", 1, 2), _fn("a.run", 1, 2)],
    )
    write_graph(c, repo_name="r", head_sha=None, index=index)
    assert [r["qualname"] for r in queries.resolve_symbol(c, "run")] == ["a.run", "b.run"]


def test_impact(conn):
    assert queries.impact(conn, ROUND) == [
        {"qualname": CHARGE, "module": "shop.payments", "depth": 1, "is_test": False},
        {"qualname": LINE, "module": "shop.pricing", "depth": 1, "is_test": False},
        {"qualname": CART_TOTAL, "module": "shop.cart", "depth": 2, "is_test": False},
        {"qualname": CALC, "module": "shop.pricing", "depth": 2, "is_test": False},
        {"qualname": T_CHARGE, "module": "tests.test_payments", "depth": 2, "is_test": True},
        {"qualname": MAIN, "module": "shop.cli", "depth": 3, "is_test": False},
        {"qualname": T_CALC, "module": "tests.test_pricing", "depth": 3, "is_test": True},
    ]


def test_impact_max_depth_and_edge_cases(conn):
    assert [r["qualname"] for r in queries.impact(conn, ROUND, max_depth=2)] == [
        CHARGE, LINE, CART_TOTAL, CALC, T_CHARGE
    ]
    assert queries.impact(conn, RECURSIVE) == []  # itself excluded
    assert queries.impact(conn, "no.such.function") == []
    for bad in (0, 21, "3", 2.0, True, "1}]->(x) DETACH DELETE x //"):
        with pytest.raises(ValueError):
            queries.impact(conn, ROUND, max_depth=bad)


def test_tests_for(conn):
    assert queries.tests_for(conn, ROUND) == [
        {"test": T_CHARGE, "module": "tests.test_payments", "static": True, "dynamic": True},
        {"test": T_CALC, "module": "tests.test_pricing", "static": True, "dynamic": False},
    ]
    assert queries.tests_for(conn, PAY_CARD) == [
        {"test": T_CHARGE, "module": "tests.test_payments", "static": False, "dynamic": True},
    ]
    assert queries.tests_for(conn, CALC) == [
        {"test": T_CALC, "module": "tests.test_pricing", "static": True, "dynamic": True},
    ]
    assert queries.tests_for(conn, ROUND, max_depth=2) == [
        {"test": T_CHARGE, "module": "tests.test_payments", "static": True, "dynamic": True},
    ]
    assert queries.tests_for(conn, RESTOCK) == []


def test_reviewers(conn):
    assert queries.reviewers(conn, CALC) == [
        {"author": "Alice Smith", "email": "alice@shop.dev", "lines": 7, "share": 0.64, "last_date": "2026-01-21"},
        {"author": "Bob", "email": "bob@shop.dev", "lines": 4, "share": 0.36, "last_date": "2026-02-10"},
    ]
    assert queries.reviewers(conn, ROUND) == []
    assert queries.reviewers(conn, "no.such.function") == []


def test_dead_code(conn):
    assert queries.dead_code(conn) == [
        {"qualname": OLD, "module": "shop.legacy", "last_author": "Dave", "last_date": "2025-03-01"},
        {"qualname": RECURSIVE, "module": "shop.legacy", "last_author": "Alice Smith", "last_date": "2026-01-05"},
    ]


def test_untested(conn):
    assert queries.untested(conn) == [
        {"qualname": CART_INIT, "module": "shop.cart"},
        {"qualname": CART_TOTAL, "module": "shop.cart"},
        {"qualname": MAIN, "module": "shop.cli"},
        {"qualname": RESTOCK, "module": "shop.inventory"},
        {"qualname": OLD, "module": "shop.legacy"},
        {"qualname": RECURSIVE, "module": "shop.legacy"},
    ]


def test_import_cycles(conn):
    assert queries.import_cycles(conn) == [
        ["shop.orders", "shop.payments"],
        ["shop.cart", "shop.orders", "shop.payments"],
    ]


def test_import_cycles_skip_non_simple_walks():
    # a<->b and a<->c: a->b->a->c->a is a closed walk but not a simple cycle.
    c = relate.connect(":memory:")
    index = CodeIndex(
        modules=[_module(m) for m in "abc"],
        imports=[ImportEdge("a", "b"), ImportEdge("b", "a"), ImportEdge("a", "c"), ImportEdge("c", "a")],
    )
    write_graph(c, repo_name="r", head_sha=None, index=index)
    assert queries.import_cycles(c) == [["a", "b"], ["a", "c"]]


def test_graph_stats_empty():
    assert queries.graph_stats(relate.connect(":memory:")) == {"nodes": {}, "relationships": {}}


# --- run_cypher --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "CREATE (:X)",
        "match (n) set n.x = 1",
        "MATCH (n) DETACH DELETE n",
        "MATCH (n) DELETE n",
        "MERGE (:X {a: 1})",
        "MATCH (n) REMOVE n.name",
        "DROP CONSTRAINT module_name",
        "LOAD CSV FROM 'file:///x.csv' AS row RETURN row",
        "UNWIND [1] AS x CALL { CREATE (:X) } IN TRANSACTIONS",
        "MATCH (n) FOREACH (x IN [1] | SET n.y = x)",
        "INSERT (:X)",
        "MATCH (n) RETURN n /* comment */ ; create (:X)",
    ],
)
def test_run_cypher_rejects_writes(conn, query):
    with pytest.raises(ValueError):
        queries.run_cypher(conn, query)
    assert queries.graph_stats(conn) == EXPECTED_STATS


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (c:Commit) WHERE c.message = 'CREATE things; DELETE others' RETURN count(c) AS n",
        "MATCH (c:Commit) RETURN count(c) AS n // DELETE everything",
        "MATCH (c:Commit) /* SET x */ RETURN count(c) AS n",
        "MATCH (c:Commit) RETURN count(c) AS n SKIP 0",
    ],
)
def test_run_cypher_allows_keywords_in_literals_and_comments(conn, query):
    rows = queries.run_cypher(conn, query)
    assert rows in ([{"n": 4}], [{"n": 0}])


def test_run_cypher_converts_values(conn):
    rows = queries.run_cypher(
        conn,
        "MATCH p = (f:Function {qualname: $q})-[c:CALLS]->(g:Function) "
        "RETURN f, c, p, {at: date('2026-01-02'), xs: [g.name]} AS extra, duration('P1D') AS d",
        {"q": LINE},
    )
    assert rows == [
        {
            "f": {
                "_labels": ["Function"],
                "qualname": LINE,
                "name": "line_total",
                "module": "shop.pricing",
                "lineno": 1,
                "end_lineno": 5,
                "is_test": False,
                "is_method": False,
            },
            "c": {"_type": "CALLS", "lineno": 3},
            "p": [
                {"_labels": ["Function"], "qualname": LINE, "name": "line_total", "module": "shop.pricing",
                 "lineno": 1, "end_lineno": 5, "is_test": False, "is_method": False},
                {"_labels": ["Function"], "qualname": ROUND, "name": "round_money", "module": "shop.money",
                 "lineno": 1, "end_lineno": 3, "is_test": False, "is_method": False},
            ],
            "extra": {"at": "2026-01-02", "xs": ["round_money"]},
            "d": "P1D",
        }
    ]
    commit = queries.run_cypher(conn, "MATCH (c:Commit {sha: 'c2'}) RETURN c.date AS date")
    assert commit == [{"date": "2026-01-21T00:30:00+01:00"}]


def test_run_cypher_limit(conn):
    rows = queries.run_cypher(conn, "MATCH (f:Function) RETURN f.qualname AS q ORDER BY q", limit=3)
    assert rows == [{"q": CART_INIT}, {"q": CART_TOTAL}, {"q": MAIN}]
    with pytest.raises(ValueError):
        queries.run_cypher(conn, "RETURN 1 AS x", limit=0)
    assert conn.autocommit is True


def test_test_module_helpers_are_not_dead_or_untested():
    index = CodeIndex(
        modules=[_module("shop.money"), _module("tests.conftest")],
        functions=[_fn(ROUND, 1, 3), _fn("tests.conftest.make_cart", 1, 4)],
    )
    with relate.connect(":memory:") as c:
        write_graph(c, repo_name="shop", head_sha=None, index=index)
        assert [r["qualname"] for r in queries.dead_code(c)] == [ROUND]
        assert [r["qualname"] for r in queries.untested(c)] == [ROUND]
