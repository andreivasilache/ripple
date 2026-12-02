"""Write a CodeIndex / History / CoverageMap into the Relate store (schema: see "Schema" in the README).

Everything is written in one explicit transaction with batched `UNWIND $rows` statements.
Nodes are MERGEd on their key property (duplicates in the input collapse), relationships
are matched on existing endpoints only, so an edge pointing at an unknown function,
commit or module is silently dropped instead of failing the whole ingest.
"""

from __future__ import annotations

from datetime import datetime, timezone

import relate

from ripple import queries
from ripple.model import CodeIndex, CoverageMap, History

BATCH_SIZE = 2000

# Unique constraints double as lookup indexes for the MERGE/MATCH below.
SCHEMA = [
    "CREATE CONSTRAINT repo_name IF NOT EXISTS FOR (n:Repo) REQUIRE n.name IS UNIQUE",
    "CREATE CONSTRAINT module_name IF NOT EXISTS FOR (n:Module) REQUIRE n.name IS UNIQUE",
    "CREATE CONSTRAINT class_qualname IF NOT EXISTS FOR (n:Class) REQUIRE n.qualname IS UNIQUE",
    "CREATE CONSTRAINT function_qualname IF NOT EXISTS FOR (n:Function) REQUIRE n.qualname IS UNIQUE",
    "CREATE CONSTRAINT commit_sha IF NOT EXISTS FOR (n:Commit) REQUIRE n.sha IS UNIQUE",
    "CREATE CONSTRAINT author_email IF NOT EXISTS FOR (n:Author) REQUIRE n.email IS UNIQUE",
]

CLEAR = "MATCH (n) DETACH DELETE n"

MERGE_REPO = """
MERGE (r:Repo {name: $name})
SET r.head_sha = $head_sha, r.indexed_at = $indexed_at
"""

MERGE_MODULES = """
UNWIND $rows AS r
MERGE (m:Module {name: r.name})
SET m.path = r.path, m.is_test = r.is_test, m.loc = r.loc
WITH m
MATCH (repo:Repo {name: $repo})
MERGE (repo)-[:CONTAINS]->(m)
"""

MERGE_CLASSES = """
UNWIND $rows AS r
MERGE (c:Class {qualname: r.qualname})
SET c.name = r.name, c.module = r.module, c.lineno = r.lineno, c.end_lineno = r.end_lineno
WITH c, r
MATCH (m:Module {name: r.module})
MERGE (m)-[:DEFINES]->(c)
"""

MERGE_FUNCTIONS = """
UNWIND $rows AS r
MERGE (f:Function {qualname: r.qualname})
SET f.name = r.name, f.module = r.module, f.lineno = r.lineno, f.end_lineno = r.end_lineno,
    f.is_test = r.is_test, f.is_method = r.is_method
WITH f, r
MATCH (m:Module {name: r.module})
MERGE (m)-[:DEFINES]->(f)
"""

MERGE_HAS_METHOD = """
UNWIND $rows AS r
MATCH (c:Class {qualname: r.cls})
MATCH (f:Function {qualname: r.fn})
MERGE (c)-[:HAS_METHOD]->(f)
"""

MERGE_INHERITS = """
UNWIND $rows AS r
MATCH (a:Class {qualname: r.child})
MATCH (b:Class {qualname: r.parent})
MERGE (a)-[:INHERITS]->(b)
"""

MERGE_IMPORTS = """
UNWIND $rows AS r
MATCH (a:Module {name: r.src})
MATCH (b:Module {name: r.dst})
MERGE (a)-[:IMPORTS]->(b)
"""

MERGE_CALLS = """
UNWIND $rows AS r
MATCH (a:Function {qualname: r.caller})
MATCH (b:Function {qualname: r.callee})
MERGE (a)-[c:CALLS]->(b)
SET c.lineno = r.lineno
"""

MERGE_AUTHORS = """
UNWIND $rows AS r
MERGE (a:Author {email: r.email})
SET a.name = r.name
"""

MERGE_COMMITS = """
UNWIND $rows AS r
MERGE (c:Commit {sha: r.sha})
SET c.date = r.date, c.message = r.message
WITH c, r
MATCH (a:Author {email: r.email})
MERGE (c)-[:AUTHORED_BY]->(a)
"""

MERGE_CHANGED = """
UNWIND $rows AS r
MATCH (c:Commit {sha: r.sha})
MATCH (m:Module {name: r.module})
MERGE (c)-[:CHANGED]->(m)
"""

MERGE_BLAMED_TO = """
UNWIND $rows AS r
MATCH (f:Function {qualname: r.function})
MATCH (c:Commit {sha: r.sha})
MERGE (f)-[b:BLAMED_TO]->(c)
SET b.lines = r.lines
"""

MERGE_EXERCISES = """
UNWIND $rows AS r
MATCH (t:Function {qualname: r.test})
MATCH (f:Function {qualname: r.function})
MERGE (t)-[e:EXERCISES]->(f)
SET e.lines = r.lines
"""


def _batches(rows: list[dict], size: int = BATCH_SIZE):
    for i in range(0, len(rows), size):
        yield rows[i : i + size]


def _run_batched(conn: relate.Connection, cypher: str, rows: list[dict], **params) -> None:
    for batch in _batches(rows):
        conn.execute(cypher, {"rows": batch, **params})


def ensure_schema(conn: relate.Connection) -> None:
    """Create the key constraints (idempotent). Skipped silently if the store refuses them
    (e.g. a read-only connection or an older engine without schema clauses)."""
    for ddl in SCHEMA:
        try:
            conn.execute(ddl)
        except relate.Error:
            return


def _dedupe(rows: list[dict], key) -> list[dict]:
    """Keep the first row per key, preserving order."""
    seen: dict = {}
    for row in rows:
        seen.setdefault(key(row), row)
    return list(seen.values())


def _code_rows(index: CodeIndex) -> dict[str, list[dict]]:
    modules = _dedupe(
        [{"name": m.name, "path": m.path, "is_test": m.is_test, "loc": m.loc} for m in index.modules],
        lambda r: r["name"],
    )
    classes = _dedupe(
        [
            {"qualname": c.qualname, "name": c.name, "module": c.module, "lineno": c.lineno, "end_lineno": c.end_lineno}
            for c in index.classes
        ],
        lambda r: r["qualname"],
    )
    functions = _dedupe(
        [
            {
                "qualname": f.qualname,
                "name": f.name,
                "module": f.module,
                "lineno": f.lineno,
                "end_lineno": f.end_lineno,
                "is_test": f.is_test,
                "is_method": f.class_qualname is not None,
                "cls": f.class_qualname,
            }
            for f in index.functions
        ],
        lambda r: r["qualname"],
    )
    has_method = [{"cls": f["cls"], "fn": f["qualname"]} for f in functions if f["cls"] is not None]
    inherits = _dedupe([{"child": e.child, "parent": e.parent} for e in index.inherits], lambda r: (r["child"], r["parent"]))
    imports = _dedupe([{"src": e.src_module, "dst": e.dst_module} for e in index.imports], lambda r: (r["src"], r["dst"]))
    calls = _dedupe(
        [{"caller": e.caller, "callee": e.callee, "lineno": e.lineno} for e in index.calls],
        lambda r: (r["caller"], r["callee"]),
    )
    return {
        "modules": modules,
        "classes": classes,
        "functions": functions,
        "has_method": has_method,
        "inherits": inherits,
        "imports": imports,
        "calls": calls,
    }


def _history_rows(history: History, index: CodeIndex) -> dict[str, list[dict]]:
    # Author name: the one used on their most recent commit.
    authors: dict[str, tuple[datetime, str]] = {}
    for c in history.commits:
        current = authors.get(c.author_email)
        if current is None or c.date >= current[0]:
            authors[c.author_email] = (c.date, c.author_name)
    commits = _dedupe(
        [{"sha": c.sha, "date": c.date, "message": c.message, "email": c.author_email} for c in history.commits],
        lambda r: r["sha"],
    )
    module_by_path = {m.path: m.name for m in index.modules}
    changed = _dedupe(
        [
            {"sha": c.sha, "module": module_by_path[p]}
            for c in history.commits
            for p in c.files
            if p in module_by_path
        ],
        lambda r: (r["sha"], r["module"]),
    )
    blame: dict[tuple[str, str], int] = {}
    for b in history.blame:
        blame[(b.function, b.sha)] = blame.get((b.function, b.sha), 0) + b.lines
    return {
        "authors": [{"email": e, "name": n} for e, (_, n) in authors.items()],
        "commits": commits,
        "changed": changed,
        "blame": [{"function": f, "sha": s, "lines": n} for (f, s), n in blame.items()],
    }


def _coverage_rows(coverage: CoverageMap) -> list[dict]:
    lines: dict[tuple[str, str], int] = {}
    for e in coverage.edges:
        key = (e.test, e.function)
        lines[key] = max(lines.get(key, 0), e.lines)
    return [{"test": t, "function": f, "lines": n} for (t, f), n in lines.items()]


def write_graph(
    conn: relate.Connection,
    *,
    repo_name: str,
    head_sha: str | None,
    index: CodeIndex,
    history: History | None = None,
    coverage: CoverageMap | None = None,
    clear: bool = True,
) -> dict:
    """Write the graph for one repo. `clear=True` wipes the store first.

    Returns the store's counts, as `queries.graph_stats`: {"nodes": {...}, "relationships": {...}}.
    """
    code = _code_rows(index)
    hist = _history_rows(history, index) if history is not None else None
    cov = _coverage_rows(coverage) if coverage is not None else None

    ensure_schema(conn)

    previous = conn.autocommit
    conn.autocommit = False
    try:
        if clear:
            conn.execute(CLEAR)
        conn.execute(
            MERGE_REPO,
            {"name": repo_name, "head_sha": head_sha, "indexed_at": datetime.now(timezone.utc)},
        )
        _run_batched(conn, MERGE_MODULES, code["modules"], repo=repo_name)
        _run_batched(conn, MERGE_CLASSES, code["classes"])
        _run_batched(conn, MERGE_FUNCTIONS, code["functions"])
        _run_batched(conn, MERGE_HAS_METHOD, code["has_method"])
        _run_batched(conn, MERGE_INHERITS, code["inherits"])
        _run_batched(conn, MERGE_IMPORTS, code["imports"])
        _run_batched(conn, MERGE_CALLS, code["calls"])
        if hist is not None:
            _run_batched(conn, MERGE_AUTHORS, hist["authors"])
            _run_batched(conn, MERGE_COMMITS, hist["commits"])
            _run_batched(conn, MERGE_CHANGED, hist["changed"])
            _run_batched(conn, MERGE_BLAMED_TO, hist["blame"])
        if cov is not None:
            _run_batched(conn, MERGE_EXERCISES, cov)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.autocommit = previous

    return queries.graph_stats(conn)
