"""The `ripple` command line.

    ripple [--store PATH] [--json] <command> ...

Commands: index, impact, tests, reviewers, dead, untested, cycles, stats, query, mcp, demo.
Results go to stdout (plain-text tables, or JSON with --json); progress and errors go to stderr.
Exit codes: 0 ok, 1 error (missing store, unknown symbol, bad query), 2 ambiguous symbol / bad usage.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import relate

from ripple import __version__, indexer, queries
from ripple.store import REPO_ROOT, connect, store_path

DEMO_DEST = REPO_ROOT / "tmp" / "shop"
DEMO_IMPACT = "shop.money.round_money"
DEMO_TESTS = ("shop.payments.PaymentProcessor._pay_card", "shop.pricing.calculate_total")
DEMO_REVIEW = "shop.pricing.calculate_total"


class CliError(Exception):
    """An error reported to the user as a message plus an exit code (no traceback)."""

    def __init__(self, message: str, code: int = 1, payload: dict | None = None):
        super().__init__(message)
        self.code = code
        self.payload = payload


# ---------------------------------------------------------------- output helpers


def _cell(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "-"
    if isinstance(value, float):
        return f"{value:.2f}"
    if isinstance(value, (dict, list)):
        return json.dumps(value, default=str)
    return str(value)


def table(headers: Sequence[str], rows: Sequence[Sequence[Any]], indent: str = "  ") -> str:
    """Render an aligned plain-text table (the last column is not padded)."""
    cells = [[_cell(v) for v in row] for row in rows]
    widths = [max([len(h)] + [len(r[i]) for r in cells]) for i, h in enumerate(headers)]

    def line(values: Sequence[str]) -> str:
        padded = [v.ljust(widths[i]) for i, v in enumerate(values[:-1])] + [values[-1]]
        return (indent + "  ".join(padded)).rstrip()

    return "\n".join([line(list(headers))] + [line(r) for r in cells])


def _dump_json(data: Any) -> None:
    print(json.dumps(data, indent=2, default=str))


def _out(args: argparse.Namespace, data: Any, render) -> None:
    if args.json:
        _dump_json(data)
    else:
        print(render(data))


def _progress(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- store + symbols


def open_store(path: Path, read_only: bool = True) -> relate.Connection:
    """Open the store, turning a missing store into a clear CliError."""
    if read_only and not path.exists():
        raise CliError(f"store not found at {path} — run `ripple demo` or `ripple index <repo>` first")
    return connect(path, read_only=read_only)


def resolve(conn: relate.Connection, name: str) -> str:
    """Resolve a (short) symbol name to one qualname: an exact match wins, else a unique suffix match."""
    matches = queries.resolve_symbol(conn, name)
    for m in matches:
        if m["qualname"] == name:
            return name
    if len(matches) == 1:
        return matches[0]["qualname"]
    if not matches:
        raise CliError(f"no function matches {name!r}", 1, {"error": "not_found", "symbol": name, "candidates": []})
    listing = "\n".join(f"  {m['qualname']}" for m in matches)
    raise CliError(
        f"{name!r} is ambiguous; candidates:\n{listing}\nuse a full qualname",
        2,
        {"error": "ambiguous", "symbol": name, "candidates": [m["qualname"] for m in matches]},
    )


# ---------------------------------------------------------------- renderers


def render_impact(data: dict) -> str:
    rows = data["callers"]
    out = [f"Impact of {data['symbol']}: {len(rows)} caller(s) up to depth {data['max_depth']}"]
    if not rows:
        out.append("  nothing calls it")
        return "\n".join(out)
    modules = {r["module"] for r in rows}
    tests = sum(1 for r in rows if r.get("is_test"))
    out.append(f"  in {len(modules)} module(s), {tests} test(s) among them, deepest chain {max(r['depth'] for r in rows)} hop(s)")
    # One aligned table, grouped by depth: the depth is printed on the first row of its group.
    table_rows, last = [], None
    for r in sorted(rows, key=lambda r: (r["depth"], r["qualname"])):
        label = "" if r["depth"] == last else f"{r['depth']} ({sum(1 for x in rows if x['depth'] == r['depth'])})"
        last = r["depth"]
        table_rows.append((label, r["qualname"], r["module"], "test" if r.get("is_test") else ""))
    out.append(table(["DEPTH", "FUNCTION", "MODULE", ""], table_rows))
    return "\n".join(out)


def render_tests(data: dict) -> str:
    rows = data["tests"]
    out = [f"Tests for {data['symbol']}: {len(rows)} test(s)"]
    if not rows:
        out.append("  no test reaches it")
        return "\n".join(out)

    def note(r: dict) -> str:
        if r.get("dynamic") and not r.get("static"):
            return "<- dynamic only: invisible to static analysis"
        if r.get("static") and not r.get("dynamic"):
            return "static only"
        return ""

    out.append(
        table(
            ["TEST", "STATIC", "DYNAMIC", ""],
            [(r["test"], r.get("static"), r.get("dynamic"), note(r)) for r in rows],
        )
    )
    return "\n".join(out)


def render_reviewers(data: dict) -> str:
    rows = data["reviewers"]
    out = [f"Reviewers for {data['symbol']}: {len(rows)} author(s) of its current lines"]
    if not rows:
        out.append("  no blame data (indexed without history?)")
        return "\n".join(out)
    out.append(
        table(
            ["AUTHOR", "EMAIL", "LINES", "SHARE", "LAST CHANGE"],
            [(r["author"], r["email"], r["lines"], f"{100 * (r.get('share') or 0):.0f}%", r.get("last_date")) for r in rows],
        )
    )
    return "\n".join(out)


def render_dead(data: dict) -> str:
    rows = data["functions"]
    out = [f"Dead code: {len(rows)} function(s) nothing calls and no test runs"]
    if rows:
        out.append(
            table(
                ["FUNCTION", "MODULE", "LAST AUTHOR", "LAST CHANGE"],
                [(r["qualname"], r["module"], r.get("last_author"), r.get("last_date")) for r in rows],
            )
        )
    return "\n".join(out)


def render_untested(data: dict) -> str:
    rows = data["functions"]
    out = [f"Untested: {len(rows)} function(s) no test reaches (statically or dynamically)"]
    if rows:
        out.append(table(["FUNCTION", "MODULE"], [(r["qualname"], r["module"]) for r in rows]))
    return "\n".join(out)


def render_cycles(data: dict) -> str:
    cycles = data["cycles"]
    out = [f"Import cycles: {len(cycles)}"]
    out += ["  " + " -> ".join(c + c[:1]) for c in cycles]
    return "\n".join(out)


def render_stats(data: dict) -> str:
    nodes, rels = data.get("nodes", {}), data.get("relationships", {})
    out = [f"Store {data['store']}: {sum(nodes.values())} nodes, {sum(rels.values())} relationships", ""]
    out.append(table(["LABEL", "NODES"], sorted(nodes.items())))
    out.append("")
    out.append(table(["TYPE", "RELATIONSHIPS"], sorted(rels.items())))
    return "\n".join(out)


def render_rows(data: dict) -> str:
    rows = data["rows"]
    if not rows:
        return "(no rows)"
    columns: list[str] = []
    for r in rows:
        columns += [k for k in r if k not in columns]
    return table(columns, [[r.get(c) for c in columns] for r in rows], indent="") + f"\n({len(rows)} row(s))"


def render_index(data: dict) -> str:
    nodes, rels = data.get("nodes", {}), data.get("relationships", {})
    tests = {True: "passed", False: "FAILED", None: "not run"}[data.get("tests_passed")]
    sha = (data.get("head_sha") or "-")[:12]
    out = [
        f"Indexed {data['repo']} @ {sha} into {data['store']} in {data['timings'].get('total', 0):.1f}s",
        f"  {sum(nodes.values())} nodes, {sum(rels.values())} relationships; tests {tests}",
        "  " + ", ".join(f"{k} {v}" for k, v in sorted(nodes.items())),
        "  " + ", ".join(f"{k} {v}" for k, v in sorted(rels.items())),
    ]
    out += [f"  warning: {w}" for w in data.get("warnings", [])]
    return "\n".join(out)


# ---------------------------------------------------------------- query helpers (shared by commands and demo)


def q_impact(conn, symbol: str, depth: int = 6) -> dict:
    q = resolve(conn, symbol)
    return {"symbol": q, "max_depth": depth, "callers": queries.impact(conn, q, max_depth=depth)}


def q_tests(conn, symbol: str, depth: int = 6) -> dict:
    q = resolve(conn, symbol)
    return {"symbol": q, "tests": queries.tests_for(conn, q, max_depth=depth)}


def q_reviewers(conn, symbol: str) -> dict:
    q = resolve(conn, symbol)
    return {"symbol": q, "reviewers": queries.reviewers(conn, q)}


# ---------------------------------------------------------------- commands


def cmd_index(args: argparse.Namespace) -> int:
    result = indexer.index_repo(
        Path(args.repo_path),
        args.store,
        coverage=not args.no_coverage,
        history=not args.no_history,
        python=args.python,
        progress=_progress,
    )
    _out(args, result, render_index)
    return 0


def _with_store(args: argparse.Namespace, fn):
    with open_store(args.store) as conn:
        return fn(conn)


def cmd_impact(args):
    _out(args, _with_store(args, lambda c: q_impact(c, args.symbol, args.depth)), render_impact)
    return 0


def cmd_tests(args):
    _out(args, _with_store(args, lambda c: q_tests(c, args.symbol, args.depth)), render_tests)
    return 0


def cmd_reviewers(args):
    _out(args, _with_store(args, lambda c: q_reviewers(c, args.symbol)), render_reviewers)
    return 0


def cmd_dead(args):
    _out(args, {"functions": _with_store(args, queries.dead_code)}, render_dead)
    return 0


def cmd_untested(args):
    _out(args, {"functions": _with_store(args, queries.untested)}, render_untested)
    return 0


def cmd_cycles(args):
    _out(args, {"cycles": _with_store(args, queries.import_cycles)}, render_cycles)
    return 0


def cmd_stats(args):
    stats = _with_store(args, queries.graph_stats)
    _out(args, {"store": str(args.store), **stats}, render_stats)
    return 0


def cmd_query(args):
    params = None
    if args.params:
        try:
            params = json.loads(args.params)
        except json.JSONDecodeError as exc:
            raise CliError(f"--params is not valid JSON: {exc}") from exc
        if not isinstance(params, dict):
            raise CliError("--params must be a JSON object")

    def run(conn):
        try:
            return queries.run_cypher(conn, args.cypher, params, limit=args.limit)
        except ValueError as exc:
            raise CliError(str(exc)) from exc

    _out(args, {"rows": _with_store(args, run)}, render_rows)
    return 0


def cmd_viz(args):
    import webbrowser

    from ripple.viz import write_viz

    out = Path(args.out) if args.out else REPO_ROOT / "tmp" / "ripple-graph.html"
    result = _with_store(args, lambda conn: write_viz(conn, out))
    _out(args, result, lambda r: f"Wrote {r['path']} ({r['nodes']} nodes, {r['edges']} relationships)")
    if args.open:
        webbrowser.open(Path(result["path"]).resolve().as_uri())
    return 0


def cmd_mcp(args):
    from ripple.mcp_server import run_stdio

    run_stdio(args.store)
    return 0


def _demo_answers(conn) -> dict:
    def safe(fn, *a):
        try:
            return fn(conn, *a)
        except CliError as exc:  # a missing demo symbol must not hide the other answers
            return {"symbol": a[0], "error": str(exc)}

    return {
        "impact": safe(q_impact, DEMO_IMPACT),
        "tests_for": [safe(q_tests, s) for s in DEMO_TESTS],
        "reviewers": safe(q_reviewers, DEMO_REVIEW),
        "dead_code": queries.dead_code(conn),
        "untested": queries.untested(conn),
        "import_cycles": queries.import_cycles(conn),
    }


def _or_error(data: dict, render) -> str:
    return f"  {data['error']}" if "error" in data else render(data)


def render_demo(data: dict) -> str:
    a = data["answers"]
    store = data["index"]["store"]
    out = [render_index(data["index"]), ""]
    out.append("=" * 72)
    out.append("Q1. What breaks if I change round_money?   (ripple impact round_money)")
    out.append("=" * 72)
    out.append(_or_error(a["impact"], render_impact))
    out.append("")
    out.append("=" * 72)
    out.append("Q2. Which tests should I run after changing X?   (ripple tests <symbol>)")
    out.append("=" * 72)
    for t in a["tests_for"]:
        out.append(_or_error(t, render_tests))
        out.append("")
    out.append("=" * 72)
    out.append("Q3. Who should review a change to calculate_total?   (ripple reviewers calculate_total)")
    out.append("=" * 72)
    out.append(_or_error(a["reviewers"], render_reviewers))
    out.append("")
    out.append("=" * 72)
    out.append("Q4. What code is dead or untested?   (ripple dead | untested | cycles)")
    out.append("=" * 72)
    out.append(render_dead({"functions": a["dead_code"]}))
    out.append("")
    out.append(render_untested({"functions": a["untested"]}))
    out.append("")
    out.append(render_cycles({"cycles": a["import_cycles"]}))
    out.append("")
    out.append("-" * 72)
    ripple = "ripple" if Path(store) == store_path() else f"ripple --store '{store}'"
    out.append("Next")
    out.append("  Claude Code: open this repo in Claude Code; .mcp.json registers the `ripple` MCP server")
    out.append("    (`.venv/bin/ripple mcp`). Approve it, then ask e.g. \"What breaks if I change round_money?\"")
    out.append("  Ad-hoc Cypher (schema: README, or the graph_schema MCP tool):")
    out.append(f"    {ripple} query \"MATCH (f:Function)<-[:CALLS]-(c) RETURN f.qualname AS fn, count(c) AS callers ORDER BY callers DESC LIMIT 5\"")
    out.append(f"  Relate CLI (optional): relate query -d '{store}'")
    return "\n".join(out)


def cmd_demo(args):
    from ripple.sample import build_sample_repo

    dest = Path(args.dest) if args.dest else DEMO_DEST
    _progress(f"building sample repo in {dest} ...")
    repo = build_sample_repo(dest, overwrite=True)
    index = indexer.index_repo(Path(repo), args.store, progress=_progress)
    with open_store(args.store) as conn:
        answers = _demo_answers(conn)
    _out(args, {"index": index, "answers": answers}, render_demo)
    return 0


# ---------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    # Global options are accepted before or after the command; SUPPRESS keeps the
    # subparser from overwriting a value given before the command.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--store", metavar="PATH", default=argparse.SUPPRESS, help="Relate store (default: $RIPPLE_STORE or store/ripple.rl)")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="machine-readable JSON output")

    parser = argparse.ArgumentParser(
        prog="ripple",
        description="See what a change ripples into: a Relate graph of your Python code (calls, tests, coverage, git history).",
        parents=[common],
    )
    parser.add_argument("--version", action="version", version=f"ripple {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>", required=True)

    def add(name: str, func, help: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help, description=help, parents=[common])
        p.set_defaults(func=func)
        return p

    p = add("index", cmd_index, "index a Python repo into the store (replaces its content)")
    p.add_argument("repo_path")
    p.add_argument("--no-coverage", action="store_true", help="skip running the test suite under coverage")
    p.add_argument("--no-history", action="store_true", help="skip git log / blame")
    p.add_argument("--python", metavar="PATH", help="interpreter used to run the repo's tests (default: this one)")

    p = add("impact", cmd_impact, "what breaks if <symbol> changes (transitive callers)")
    p.add_argument("symbol")
    p.add_argument("--depth", type=int, default=6, metavar="N", help="max call depth (default 6)")

    p = add("tests", cmd_tests, "which tests to run after changing <symbol> (static + coverage)")
    p.add_argument("symbol")
    p.add_argument("--depth", type=int, default=6, metavar="N", help="max call depth (default 6)")

    p = add("reviewers", cmd_reviewers, "who should review a change to <symbol> (git blame)")
    p.add_argument("symbol")

    add("dead", cmd_dead, "functions nothing calls and no test executes")
    add("untested", cmd_untested, "functions no test reaches")
    add("cycles", cmd_cycles, "module import cycles")
    add("stats", cmd_stats, "node and relationship counts")

    p = add("query", cmd_query, "run a read-only Cypher query")
    p.add_argument("cypher")
    p.add_argument("--params", metavar="JSON", help='query parameters as a JSON object, e.g. \'{"q": "shop.money.round_money"}\'')
    p.add_argument("--limit", type=int, default=200, help="max rows (default 200)")

    p = add("viz", cmd_viz, "write an interactive HTML page of the graph")
    p.add_argument("--out", metavar="FILE", help="output file (default: tmp/ripple-graph.html)")
    p.add_argument("--open", action="store_true", help="open the page in the default browser")

    add("mcp", cmd_mcp, "run the MCP server over stdio (for Claude Code)")

    p = add("demo", cmd_demo, "build the sample `shop` repo, index it and answer the demo questions")
    p.add_argument("--dest", metavar="DIR", help=f"where to build the sample repo (default: {DEMO_DEST})")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # --help / usage errors
        return exc.code if isinstance(exc.code, int) else 2
    args.store = store_path(getattr(args, "store", None))
    args.json = getattr(args, "json", False)

    try:
        return args.func(args)
    except CliError as exc:
        if args.json and exc.payload is not None:
            _dump_json(exc.payload)
        print(f"ripple: {exc}", file=sys.stderr)
        return exc.code
    except relate.Error as exc:
        print(f"ripple: store error ({args.store}): {exc}", file=sys.stderr)
        return 1
    except FileNotFoundError as exc:
        print(f"ripple: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
