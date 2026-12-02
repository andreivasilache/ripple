"""MCP server tests over the SDK's in-process client. Queries are faked; the store is a real
(tiny) Relate file so the open/close-per-call behaviour is exercised."""

from __future__ import annotations

import json

import anyio
import pytest
from mcp import Client

from ripple import mcp_server, queries
from ripple.store import connect

FUNCTIONS = [
    "shop.money.round_money",
    "shop.orders.Order.charge",
    "shop.payments.PaymentProcessor._pay_card",
    "shop.payments.PaymentProcessor.charge",
]

EXPECTED_TOOLS = {
    "find_symbol", "impact", "tests_for", "reviewers", "dead_code",
    "untested", "import_cycles", "graph_stats", "cypher", "graph_schema",
}


def fake_resolve(conn, name):
    hits = [q for q in FUNCTIONS if q == name] or [q for q in FUNCTIONS if q.endswith("." + name)]
    return [{"qualname": q, "module": q.rsplit(".", 1)[0], "lineno": 1, "is_test": False} for q in sorted(hits)]


@pytest.fixture
def store(tmp_path):
    path = tmp_path / "ripple.rl"
    with connect(path) as conn:
        conn.execute("CREATE (:Repo {name: 'shop'})")
    return path


@pytest.fixture
def fakes(monkeypatch):
    seen = {}
    monkeypatch.setattr(queries, "resolve_symbol", fake_resolve)

    def impact(conn, q, max_depth=6):
        seen["impact"] = (q, max_depth)
        return [{"qualname": "shop.pricing.calculate_total", "module": "shop.pricing", "depth": 1, "is_test": False}]

    def tests_for(conn, q, max_depth=6):
        seen["tests_for"] = q
        return [
            {"test": "tests.test_payments.test_card", "module": "tests.test_payments", "static": False, "dynamic": True},
            {"test": "tests.test_pricing.test_total", "module": "tests.test_pricing", "static": True, "dynamic": True},
        ]

    def run_cypher(conn, query, params=None, limit=200):
        if "DELETE" in query:
            raise ValueError("write clauses are not allowed: DELETE")
        seen["cypher"] = (query, params)
        # Real data can carry driver values (e.g. dates); tools must still return JSON.
        import datetime

        return [{"n": 1, "when": datetime.date(2026, 1, 2)}]

    monkeypatch.setattr(queries, "impact", impact)
    monkeypatch.setattr(queries, "tests_for", tests_for)
    monkeypatch.setattr(queries, "reviewers", lambda conn, q: [{"author": "Alice", "email": "a@x", "lines": 3, "share": 1.0, "last_date": "2026-01-02"}])
    monkeypatch.setattr(queries, "dead_code", lambda conn: [{"qualname": "shop.legacy.old", "module": "shop.legacy", "last_author": "Dave", "last_date": "2025-01-01"}])
    monkeypatch.setattr(queries, "untested", lambda conn: [{"qualname": "shop.inventory.restock", "module": "shop.inventory"}])
    monkeypatch.setattr(queries, "import_cycles", lambda conn: [["shop.orders", "shop.payments"]])
    monkeypatch.setattr(queries, "graph_stats", lambda conn: {"nodes": {"Function": 4}, "relationships": {"CALLS": 3}})
    monkeypatch.setattr(queries, "run_cypher", run_cypher)
    return seen


def call(server, name, args=None):
    """Call one tool through an in-process MCP client; returns (is_error, payload)."""

    async def go():
        async with Client(server) as client:
            return await client.call_tool(name, args or {})

    result = anyio.run(go)
    text = "".join(c.text for c in result.content)
    if result.is_error:
        return True, text
    try:
        return False, json.loads(text)
    except json.JSONDecodeError:
        return False, text


def test_tools_listed_with_descriptions(store):
    server = mcp_server.build_server(store)

    async def go():
        async with Client(server) as client:
            return client.instructions, (await client.list_tools()).tools

    instructions, tools = anyio.run(go)
    assert {t.name for t in tools} == EXPECTED_TOOLS
    assert all(t.description for t in tools)
    assert all(t.annotations and t.annotations.read_only_hint for t in tools)
    assert "impact" in instructions and "before editing" in instructions.lower()
    schema = {t.name: t.input_schema for t in tools}
    assert schema["impact"]["required"] == ["symbol"]
    assert "max_depth" in schema["impact"]["properties"]
    assert schema["cypher"]["required"] == ["query"]


def test_symbol_tools_resolve_short_names(store, fakes):
    server = mcp_server.build_server(store)
    err, data = call(server, "impact", {"symbol": "round_money", "max_depth": 3})
    assert not err
    assert data["symbol"] == "shop.money.round_money" and data["count"] == 1
    assert fakes["impact"] == ("shop.money.round_money", 3)

    err, data = call(server, "tests_for", {"symbol": "_pay_card"})
    assert not err
    assert fakes["tests_for"] == "shop.payments.PaymentProcessor._pay_card"
    assert data["dynamic_only"] == ["tests.test_payments.test_card"]

    err, data = call(server, "reviewers", {"symbol": "shop.money.round_money"})
    assert not err and data["reviewers"][0]["author"] == "Alice"


def test_ambiguous_and_unknown_symbols(store, fakes):
    server = mcp_server.build_server(store)
    err, text = call(server, "impact", {"symbol": "charge"})
    assert err
    assert "ambiguous" in text
    assert "shop.orders.Order.charge" in text and "shop.payments.PaymentProcessor.charge" in text
    assert "impact" not in fakes

    err, text = call(server, "reviewers", {"symbol": "nope"})
    assert err and "No function matches 'nope'" in text

    err, data = call(server, "find_symbol", {"name": "charge"})
    assert not err and [m["qualname"] for m in data["matches"]] == FUNCTIONS[1:2] + FUNCTIONS[3:4]


def test_listing_tools(store, fakes):
    server = mcp_server.build_server(store)
    assert call(server, "dead_code")[1]["functions"][0]["qualname"] == "shop.legacy.old"
    assert call(server, "untested")[1] == {"count": 1, "functions": [{"qualname": "shop.inventory.restock", "module": "shop.inventory"}]}
    assert call(server, "import_cycles")[1] == {"count": 1, "cycles": [["shop.orders", "shop.payments"]]}
    stats = call(server, "graph_stats")[1]
    assert stats["nodes"] == {"Function": 4} and stats["store"] == str(store)


def test_cypher_tool(store, fakes):
    server = mcp_server.build_server(store)
    err, data = call(server, "cypher", {"query": "MATCH (f) RETURN 1 AS n", "params": {"q": "x"}})
    assert not err
    assert data == {"count": 1, "rows": [{"n": 1, "when": "2026-01-02"}]}
    assert fakes["cypher"] == ("MATCH (f) RETURN 1 AS n", {"q": "x"})

    err, text = call(server, "cypher", {"query": "MATCH (n) DELETE n"})
    assert err and "not allowed" in text


def test_graph_schema_tool(store):
    err, text = call(mcp_server.build_server(store), "graph_schema")
    assert not err
    for token in ("Function", "CALLS", "EXERCISES", "BLAMED_TO", "qualname"):
        assert token in text


def test_missing_store(tmp_path, fakes):
    missing = tmp_path / "missing.rl"
    server = mcp_server.build_server(missing)
    err, text = call(server, "dead_code")
    assert err and "store not found" in text and "ripple demo" in text
    assert not missing.exists()


def test_store_is_closed_between_calls(store, fakes):
    server = mcp_server.build_server(store)
    assert not call(server, "dead_code")[0]
    # A writer can only open the store if the tool released its read-only handle.
    with connect(store) as conn:
        conn.execute("CREATE (:Repo {name: 'again'})")
    assert not call(server, "graph_stats")[0]


def test_stdio_transport_smoke(store):
    """The real `ripple mcp` entry point speaks MCP over stdio (nothing else on stdout)."""
    import sys

    from mcp import StdioServerParameters

    params = StdioServerParameters(command=sys.executable, args=["-m", "ripple.cli", "--store", str(store), "mcp"])

    async def go():
        async with Client(params) as client:
            tools = (await client.list_tools()).tools
            schema = await client.call_tool("graph_schema", {})
            return {t.name for t in tools}, schema.content[0].text

    names, text = anyio.run(go)
    assert names == EXPECTED_TOOLS
    assert "CALLS" in text
