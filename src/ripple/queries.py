"""The questions Ripple answers, as Cypher over the Relate store.

Every function takes an open `relate.Connection` and returns plain Python data
(lists of dicts with the keys documented below), so the CLI, the MCP server
and the tests all share one implementation. See the "Schema" section of the README.
"""

from __future__ import annotations

import datetime as dt
import re

import relate

MAX_DEPTH_LIMIT = 20

# Relate does not accept parameters as variable-length bounds, so the depth is formatted
# into the query after `_depth` validated it. `ANY SHORTEST` keeps traversals linear even
# on dense call graphs (plain `-[:CALLS*1..6]->` enumerates every path).
IMPACT = """
MATCH p = ANY SHORTEST (c:Function)-[:CALLS]->{{1,{depth}}}(t:Function {{qualname: $qualname}})
WHERE c <> t
RETURN c.qualname AS qualname, c.module AS module, length(p) AS depth, c.is_test AS is_test
ORDER BY depth, qualname
"""

TESTS_STATIC = """
MATCH p = ANY SHORTEST (t:Function {{is_test: true}})-[:CALLS]->{{1,{depth}}}(f:Function {{qualname: $qualname}})
WHERE t <> f
RETURN DISTINCT t.qualname AS test, t.module AS module
"""

TESTS_DYNAMIC = """
MATCH (t:Function)-[:EXERCISES]->(f:Function {qualname: $qualname})
WHERE t <> f
RETURN DISTINCT t.qualname AS test, t.module AS module
"""

RESOLVE_EXACT = """
MATCH (f:Function {qualname: $name})
RETURN f.qualname AS qualname, f.module AS module, f.lineno AS lineno, f.is_test AS is_test
"""

RESOLVE_SUFFIX = """
MATCH (f:Function)
WHERE f.qualname ENDS WITH $suffix
RETURN f.qualname AS qualname, f.module AS module, f.lineno AS lineno, f.is_test AS is_test
ORDER BY qualname
"""

REVIEWERS = """
MATCH (:Function {qualname: $qualname})-[b:BLAMED_TO]->(c:Commit)-[:AUTHORED_BY]->(a:Author)
WITH a, sum(b.lines) AS lines, max(c.date) AS last
RETURN a.name AS author, a.email AS email, lines, toString(date(last)) AS last_date
"""

# A function only calling itself (recursion) still counts as dead. Functions in test modules
# (fixtures, helpers) are test infrastructure, not production code, so they are left out.
DEAD_CODE = """
MATCH (:Module {is_test: false})-[:DEFINES]->(f:Function {is_test: false})
WHERE NOT EXISTS { MATCH (g:Function)-[:CALLS]->(f) WHERE g <> f }
  AND NOT EXISTS { MATCH (:Function)-[:EXERCISES]->(f) }
  AND NOT f.name =~ '__.+__'
  AND f.name <> 'main'
OPTIONAL MATCH (f)-[:BLAMED_TO]->(c:Commit)-[:AUTHORED_BY]->(a:Author)
WITH f, a, c ORDER BY c.date DESC, a.email
WITH f, head(collect({author: a.name, date: c.date})) AS last
RETURN f.qualname AS qualname, f.module AS module,
       last.author AS last_author, toString(date(last.date)) AS last_date
ORDER BY qualname
"""

# `NOT EXISTS { (t)-[:CALLS*1..6]->(f) }` per function is far too slow; instead compute the
# set of functions tests reach and take the complement in Python.
REACHED_BY_TESTS = """
MATCH (t:Function {{is_test: true}})
MATCH ANY SHORTEST (t)-[:CALLS]->{{1,{depth}}}(f:Function)
RETURN DISTINCT f.qualname AS qualname
UNION
MATCH (:Function)-[:EXERCISES]->(f:Function)
RETURN DISTINCT f.qualname AS qualname
"""

NON_TEST_FUNCTIONS = """
MATCH (:Module {is_test: false})-[:DEFINES]->(f:Function {is_test: false})
RETURN f.qualname AS qualname, f.module AS module
ORDER BY qualname
"""

IMPORT_CYCLES = """
MATCH p = (m:Module)-[:IMPORTS*1..{length}]->(m)
WITH [n IN nodes(p) | n.name] AS names
WHERE all(x IN names WHERE names[0] <= x)
RETURN DISTINCT names
"""

UNTESTED_DEPTH = 6
CYCLE_MAX_LENGTH = 8

NODE_COUNTS = "MATCH (n) UNWIND labels(n) AS label RETURN label, count(*) AS n"
REL_COUNTS = "MATCH ()-[r]->() RETURN type(r) AS type, count(*) AS n"

# Clauses an agent query may not use. Matched as whole words, outside string literals and
# comments, and not as a property/function name (`n.set`, `x.delete`).
_WRITE_CLAUSE = re.compile(
    r"(?<![.\w$])(?:CREATE|MERGE|SET|DELETE|DETACH|REMOVE|DROP|FOREACH|INSERT|ALTER|RENAME|GRANT|DENY|REVOKE)\b"
    r"|(?<![.\w$])LOAD\s+CSV\b"
    r"|\bIN\s+(?:CONCURRENT\s+)?TRANSACTIONS\b",
    re.IGNORECASE,
)
# String literals ('...' / "..." with backslash escapes), quoted identifiers and comments.
_LITERALS_AND_COMMENTS = re.compile(
    r"'(?:[^'\\]|\\.)*'"
    r'|"(?:[^"\\]|\\.)*"'
    r"|`[^`]*`"
    r"|//[^\n]*"
    r"|/\*.*?\*/",
    re.DOTALL,
)


def _depth(value: int, name: str = "max_depth") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_DEPTH_LIMIT:
        raise ValueError(f"{name} must be an int between 1 and {MAX_DEPTH_LIMIT}, got {value!r}")
    return value


def _rows(conn: relate.Connection, cypher: str, params: dict | None = None) -> list[dict]:
    return [dict(r) for r in conn.execute(cypher, params or {})]


def resolve_symbol(conn: relate.Connection, name: str) -> list[dict]:
    """Find functions matching `name`: exact qualname first, else qualname suffix match
    (`calculate_total`, `pricing.calculate_total`, `PaymentProcessor.charge`).

    Returns [{qualname, module, lineno, is_test}] sorted by qualname; empty if nothing matches.
    """
    name = name.strip()
    if not name:
        return []
    rows = _rows(conn, RESOLVE_EXACT, {"name": name})
    if rows:
        return rows
    return _rows(conn, RESOLVE_SUFFIX, {"suffix": "." + name})


def impact(conn: relate.Connection, qualname: str, max_depth: int = 6) -> list[dict]:
    """What breaks if `qualname` changes: every function that calls it directly or transitively
    (reverse CALLS), at its shortest distance.

    Returns [{qualname, module, depth, is_test}] sorted by (depth, qualname). The function itself is excluded.
    """
    cypher = IMPACT.format(depth=_depth(max_depth))
    return _rows(conn, cypher, {"qualname": qualname})


def tests_for(conn: relate.Connection, qualname: str, max_depth: int = 6) -> list[dict]:
    """Which tests to run after changing `qualname`.

    static  = the test reaches it through CALLS (any depth up to max_depth)
    dynamic = coverage shows the test executed it (EXERCISES)
    Returns [{test, module, static, dynamic}] sorted by test.
    """
    params = {"qualname": qualname}
    found: dict[str, dict] = {}
    for row in _rows(conn, TESTS_STATIC.format(depth=_depth(max_depth)), params):
        found[row["test"]] = {"test": row["test"], "module": row["module"], "static": True, "dynamic": False}
    for row in _rows(conn, TESTS_DYNAMIC, params):
        entry = found.setdefault(
            row["test"], {"test": row["test"], "module": row["module"], "static": False, "dynamic": False}
        )
        entry["dynamic"] = True
    return [found[t] for t in sorted(found)]


def reviewers(conn: relate.Connection, qualname: str) -> list[dict]:
    """Who should review a change to `qualname`: authors of its current lines (blame).

    Returns [{author, email, lines, share, last_date}] sorted by lines desc, where share is
    lines / total blamed lines of the function (0..1) and last_date is the ISO date of that
    author's most recent commit touching the function.
    """
    rows = _rows(conn, REVIEWERS, {"qualname": qualname})
    total = sum(r["lines"] for r in rows)
    out = [
        {
            "author": r["author"],
            "email": r["email"],
            "lines": r["lines"],
            "share": round(r["lines"] / total, 2) if total else 0.0,
            "last_date": r["last_date"],
        }
        for r in rows
    ]
    out.sort(key=lambda r: (-r["lines"], r["email"]))
    return out


def dead_code(conn: relate.Connection) -> list[dict]:
    """Non-test functions nothing calls (no incoming CALLS) and no test executes (no incoming EXERCISES).
    Dunder methods, `main` entrypoints and helpers in test modules are excluded.

    Returns [{qualname, module, last_author, last_date}] sorted by qualname.
    """
    return _rows(conn, DEAD_CODE)


def untested(conn: relate.Connection) -> list[dict]:
    """Non-test functions that no test reaches, statically or dynamically.
    Helpers in test modules are excluded.

    Returns [{qualname, module}] sorted by qualname.
    """
    reached = {r["qualname"] for r in _rows(conn, REACHED_BY_TESTS.format(depth=UNTESTED_DEPTH))}
    return [r for r in _rows(conn, NON_TEST_FUNCTIONS) if r["qualname"] not in reached]


def import_cycles(conn: relate.Connection) -> list[list[str]]:
    """Module import cycles. Each cycle is a list of module names starting at its
    alphabetically smallest member, without repeating it at the end; cycles are deduplicated.
    """
    cycles: set[tuple[str, ...]] = set()
    for row in conn.execute(IMPORT_CYCLES.format(length=CYCLE_MAX_LENGTH)):
        names = list(row["names"])[:-1]  # drop the closing repeat of the start
        if not names or len(set(names)) != len(names):
            continue  # not a simple cycle (passes through a module twice)
        start = names.index(min(names))
        cycles.add(tuple(names[start:] + names[:start]))
    # Shortest cycles first, then alphabetically.
    return [list(c) for c in sorted(cycles, key=lambda c: (len(c), c))]


def graph_stats(conn: relate.Connection) -> dict:
    """Counts per node label and relationship type: {"nodes": {label: n}, "relationships": {type: n}}."""
    nodes = {r["label"]: r["n"] for r in conn.execute(NODE_COUNTS)}
    rels = {r["type"]: r["n"] for r in conn.execute(REL_COUNTS)}
    return {
        "nodes": dict(sorted(nodes.items())),
        "relationships": dict(sorted(rels.items())),
    }


def _check_read_only(query: str) -> None:
    stripped = _LITERALS_AND_COMMENTS.sub(" ", query)
    match = _WRITE_CLAUSE.search(stripped)
    if match:
        clause = " ".join(match.group(0).split()).upper()
        raise ValueError(f"only read queries are allowed (found {clause})")


def _plain(value):
    """Convert Relate result values into JSON-serializable Python."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, relate.Node):
        return {"_labels": list(value.labels), **{k: _plain(v) for k, v in value.items()}}
    if isinstance(value, relate.Relationship):
        return {"_type": value.type, **{k: _plain(v) for k, v in value.items()}}
    if isinstance(value, relate.Path):
        return [_plain(n) for n in value.nodes]
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_plain(v) for v in value]
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    return str(value)  # Duration (ISO 8601), Point, Vector, ...


def run_cypher(conn: relate.Connection, query: str, params: dict | None = None, limit: int = 200) -> list[dict]:
    """Run an arbitrary read query for agents. Rejects write clauses (CREATE, MERGE, SET, DELETE,
    REMOVE, DROP, LOAD CSV) with ValueError. Returns at most `limit` rows as plain dicts
    (nodes converted to their property dicts)."""
    _check_read_only(query)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError(f"limit must be a positive int, got {limit!r}")
    # Defense in depth: on an autocommit connection, run inside a transaction that is
    # always rolled back, so nothing the filter missed can persist.
    sandbox = conn.autocommit
    if sandbox:
        conn.autocommit = False
    try:
        cursor = conn.execute(query, params or {})
        rows = cursor.fetchmany(limit)
        return [{str(k): _plain(v) for k, v in row.items()} for row in rows]
    finally:
        if sandbox:
            conn.rollback()
            conn.autocommit = True
