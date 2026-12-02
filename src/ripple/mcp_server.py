"""MCP server exposing the Ripple graph to coding agents (Claude Code) over stdio.

Every tool is a thin wrapper over `ripple.queries`. Each call opens the Relate store
read-only and closes it again: a `.rl` store cannot have a reader beside a writer, so
holding it open would block `ripple index` / `ripple demo` while the agent is connected.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

import relate
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from ripple import queries
from ripple.store import connect, store_path

T = TypeVar("T")

INSTRUCTIONS = """\
Ripple is a graph of this Python codebase (functions, calls, tests, coverage, git blame) stored in Relate.
Use it BEFORE editing a function, instead of grepping for callers:
- impact(symbol): every function that calls it directly or transitively — what may break.
- tests_for(symbol): the tests to run afterwards. `static` = reaches it through calls,
  `dynamic` = coverage saw it run; dynamic-only tests are ones static analysis cannot see (e.g. getattr dispatch).
- reviewers(symbol): who wrote its current lines (git blame), i.e. who to ask / request review from.
For cleanups use dead_code(), untested() and import_cycles(). Symbols accept short names
(`calculate_total`, `PaymentProcessor.charge`); if a name is ambiguous the error lists the candidates —
use find_symbol(name) to look one up. For anything else, read graph_schema() and run a read-only cypher(query).
"""

GRAPH_SCHEMA = """\
Ripple graph schema (Relate, Cypher 25)

Nodes
  (:Repo     {name, head_sha, indexed_at})
  (:Module   {name, path, is_test, loc})                       name is dotted: 'shop.pricing'
  (:Class    {qualname, name, module, lineno, end_lineno})
  (:Function {qualname, name, module, lineno, end_lineno, is_test, is_method})
  (:Commit   {sha, date (DATETIME), message})
  (:Author   {email (key), name})

Relationships
  (Repo)-[:CONTAINS]->(Module)
  (Module)-[:DEFINES]->(Class)
  (Module)-[:DEFINES]->(Function)              all functions, methods included
  (Class)-[:HAS_METHOD]->(Function)
  (Class)-[:INHERITS]->(Class)
  (Module)-[:IMPORTS]->(Module)                repo-internal modules only
  (Function)-[:CALLS {lineno}]->(Function)     static, from the AST
  (Function)-[:EXERCISES {lines}]->(Function)  test -> function, from coverage (dynamic)
  (Commit)-[:AUTHORED_BY]->(Author)
  (Commit)-[:CHANGED]->(Module)
  (Function)-[:BLAMED_TO {lines}]->(Commit)    git blame at HEAD, lines of the function per commit

Naming
  Qualnames are '<module>.<name>' or '<module>.<Class>.<method>', e.g. 'shop.pricing.calculate_total',
  'shop.payments.PaymentProcessor.charge'. Paths are POSIX, relative to the repo root.

Tips
  - Variable-length paths work: MATCH p=(c:Function)-[:CALLS*1..6]->(f:Function {qualname: $q})
    RETURN c.qualname, min(length(p)) AS depth
  - No APOC/GDS; use elementId() instead of id(). Dates: toString(date(c.date)).
  - Every named $param used in the query must be supplied.

Examples
  // most called functions
  MATCH (f:Function)<-[:CALLS]-(c) RETURN f.qualname AS fn, count(c) AS callers ORDER BY callers DESC LIMIT 10
  // who touched a module most
  MATCH (m:Module {name: 'shop.pricing'})<-[:CHANGED]-(c:Commit)-[:AUTHORED_BY]->(a:Author)
  RETURN a.name AS author, count(c) AS commits ORDER BY commits DESC
"""

_READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


def _jsonable(value: Any) -> Any:
    """Round-trip through JSON so dates and other driver values become plain strings."""
    return json.loads(json.dumps(value, default=str))


def pick_symbol(name: str, matches: list[dict]) -> str:
    """Choose one qualname from `resolve_symbol` matches, or raise ToolError explaining why not."""
    for m in matches:
        if m["qualname"] == name:
            return name
    if len(matches) == 1:
        return matches[0]["qualname"]
    if not matches:
        raise ToolError(
            f"No function matches {name!r}. Use find_symbol with a shorter name, or cypher to search "
            "(e.g. MATCH (f:Function) WHERE f.name CONTAINS 'part' RETURN f.qualname)."
        )
    listing = "\n".join(f"  - {m['qualname']}" for m in matches)
    raise ToolError(
        f"{name!r} is ambiguous: it matches {len(matches)} functions:\n{listing}\n"
        "Call the tool again with one of these full qualnames."
    )


def build_server(store: Path | None = None) -> MCPServer:
    """Create the Ripple MCP server reading the store at `store` (default: `ripple.store.store_path()`)."""
    store_file = store_path(store)

    def with_conn(fn: Callable[[relate.Connection], T]) -> T:
        if not store_file.exists():
            raise ToolError(
                f"Ripple store not found at {store_file} — run `ripple demo` or `ripple index <repo>` first."
            )
        try:
            with connect(store_file, read_only=True) as conn:
                return fn(conn)
        except relate.Error as exc:
            raise ToolError(
                f"Relate error on {store_file}: {exc} (if `ripple index` is running, retry when it finishes)"
            ) from exc

    def resolved(conn: relate.Connection, symbol: str) -> str:
        return pick_symbol(symbol, queries.resolve_symbol(conn, symbol))

    server = MCPServer(name="ripple", instructions=INSTRUCTIONS, log_level="WARNING")
    tool = server.tool

    @tool(annotations=_READ_ONLY)
    def find_symbol(name: str) -> dict:
        """Look up functions by name. Accepts a full qualname ('shop.pricing.calculate_total') or a suffix
        ('calculate_total', 'pricing.calculate_total', 'PaymentProcessor.charge').
        Returns {query, matches: [{qualname, module, lineno, is_test}]}."""
        matches = with_conn(lambda conn: queries.resolve_symbol(conn, name))
        return _jsonable({"query": name, "matches": matches})

    @tool(annotations=_READ_ONLY)
    def impact(symbol: str, max_depth: int = 6) -> dict:
        """What breaks if `symbol` changes: every function that calls it directly or transitively
        (up to `max_depth` hops), with its shortest distance. Use before editing a function.
        Returns {symbol, max_depth, count, callers: [{qualname, module, depth, is_test}]} sorted by depth."""

        def run(conn):
            q = resolved(conn, symbol)
            return q, queries.impact(conn, q, max_depth=max_depth)

        q, rows = with_conn(run)
        return _jsonable({"symbol": q, "max_depth": max_depth, "count": len(rows), "callers": rows})

    @tool(annotations=_READ_ONLY)
    def tests_for(symbol: str) -> dict:
        """Which tests to run after changing `symbol`. static = the test reaches it through calls;
        dynamic = coverage shows the test executed it. Tests that are dynamic-only are invisible to
        static analysis (e.g. getattr dispatch) — run them too.
        Returns {symbol, count, tests: [{test, module, static, dynamic}], dynamic_only: [test]}."""

        def run(conn):
            q = resolved(conn, symbol)
            return q, queries.tests_for(conn, q)

        q, rows = with_conn(run)
        dynamic_only = [r["test"] for r in rows if r.get("dynamic") and not r.get("static")]
        return _jsonable({"symbol": q, "count": len(rows), "tests": rows, "dynamic_only": dynamic_only})

    @tool(annotations=_READ_ONLY)
    def reviewers(symbol: str) -> dict:
        """Who should review a change to `symbol`: the authors of its current lines (git blame at HEAD).
        Returns {symbol, reviewers: [{author, email, lines, share, last_date}]} sorted by lines desc;
        share is the fraction (0..1) of the function's lines, last_date the author's latest commit on it."""

        def run(conn):
            q = resolved(conn, symbol)
            return q, queries.reviewers(conn, q)

        q, rows = with_conn(run)
        return _jsonable({"symbol": q, "reviewers": rows})

    @tool(annotations=_READ_ONLY)
    def dead_code() -> dict:
        """Non-test functions that nothing calls and no test executes (dunders and `main` excluded),
        with who last touched them. Candidates for deletion.
        Returns {count, functions: [{qualname, module, last_author, last_date}]}."""
        rows = with_conn(queries.dead_code)
        return _jsonable({"count": len(rows), "functions": rows})

    @tool(annotations=_READ_ONLY)
    def untested() -> dict:
        """Non-test functions that no test reaches, neither through calls nor in coverage.
        Returns {count, functions: [{qualname, module}]}."""
        rows = with_conn(queries.untested)
        return _jsonable({"count": len(rows), "functions": rows})

    @tool(annotations=_READ_ONLY)
    def import_cycles() -> dict:
        """Module import cycles in the repo. Each cycle is a list of module names starting at its
        alphabetically smallest member. Returns {count, cycles: [[module, ...]]}."""
        cycles = with_conn(queries.import_cycles)
        return _jsonable({"count": len(cycles), "cycles": cycles})

    @tool(annotations=_READ_ONLY)
    def graph_stats() -> dict:
        """Size of the graph: node counts per label and relationship counts per type, plus the store path.
        Returns {store, nodes: {label: n}, relationships: {type: n}}."""
        stats = with_conn(queries.graph_stats)
        return _jsonable({"store": str(store_file), **stats})

    @tool(annotations=_READ_ONLY)
    def cypher(query: str, params: dict | None = None) -> dict:
        """Run a read-only Cypher 25 query against the graph (write clauses are rejected; at most 200 rows).
        Call graph_schema first to see labels, properties and relationship types. Pass every $param
        used in the query in `params`. Returns {count, rows: [{column: value}]}; nodes come back as property dicts."""

        def run(conn):
            try:
                return queries.run_cypher(conn, query, params)
            except ValueError as exc:
                raise ToolError(str(exc)) from exc

        rows = with_conn(run)
        return _jsonable({"count": len(rows), "rows": rows})

    @tool(annotations=_READ_ONLY)
    def graph_schema() -> str:
        """The Ripple graph schema (labels, properties, relationship types, naming conventions) with
        example Cypher. Read it before writing a query for the cypher tool."""
        return GRAPH_SCHEMA

    return server


def run_stdio(store: Path | None = None) -> None:
    """Serve the Ripple tools over stdio until the client disconnects."""
    build_server(store).run("stdio")
