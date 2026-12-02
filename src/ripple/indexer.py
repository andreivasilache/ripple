"""Orchestration: parse a repo, read its git history, measure coverage and write the graph.

    index_repo(root, store) -> counts + timings

The extractors are imported lazily so the CLI keeps working (e.g. `ripple --help`,
query commands) even if one of them is broken.
"""

from __future__ import annotations

import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from ripple.store import connect, store_path

Progress = Callable[[str], None]


def git_head_sha(root: Path) -> str | None:
    """The HEAD commit of `root`, or None if it is not a git repo (or git is missing)."""
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    sha = out.stdout.strip()
    return sha or None


def index_repo(
    root: Path,
    store: Path | None = None,
    *,
    coverage: bool = True,
    history: bool = True,
    python: str | None = None,
    progress: Progress | None = None,
) -> dict:
    """Index the Python repo at `root` into the Relate store (replacing its previous content).

    Steps: parse (AST) -> git history -> coverage (runs the repo's pytest suite) -> write_graph.
    History is skipped when `root` is not a git repo; a failing history or coverage step is
    recorded in `warnings` instead of aborting the index. `progress` receives one line per step
    (nothing is printed otherwise, so stdout stays clean).

    Returns {"repo", "root", "store", "head_sha", "nodes": {label: n}, "relationships": {type: n},
    "tests_passed" (bool, or None when coverage did not run), "warnings": [str],
    "timings": {step: seconds}}.
    """
    from ripple.ingest import write_graph
    from ripple.parse import parse_repo

    say = progress or (lambda _msg: None)
    root = Path(root).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"repo not found: {root}")
    store_file = store_path(store)

    timings: dict[str, float] = {}
    warnings: list[str] = []
    started = time.perf_counter()

    def timed(step: str, fn):
        t0 = time.perf_counter()
        try:
            return fn()
        finally:
            timings[step] = round(time.perf_counter() - t0, 3)

    head_sha = git_head_sha(root)

    say(f"parsing {root} ...")
    index = timed("parse", lambda: parse_repo(root))
    say(f"  {len(index.modules)} modules, {len(index.functions)} functions, {len(index.calls)} calls")

    hist = None
    if history and head_sha is None:
        warnings.append("no git HEAD (not a git repo, or no commits yet): history skipped")
        say(f"  {warnings[-1]}")
    elif history:
        from ripple.history import read_history

        say("reading git history ...")
        try:
            hist = timed("history", lambda: read_history(root, index))
            say(f"  {len(hist.commits)} commits, {len(hist.blame)} blame entries")
        except Exception as exc:  # noqa: BLE001 — a broken history must not block the index
            warnings.append(f"history failed: {exc}")
            say(f"  history failed: {exc}")

    cov = None
    if coverage:
        from ripple.coverage_map import measure_coverage

        say("running tests under coverage ...")
        try:
            cov = timed("coverage", lambda: measure_coverage(root, index, python=python))
            state = "passed" if cov.passed else "FAILED"
            say(f"  tests {state}, {len(cov.edges)} test -> function edges")
        except Exception as exc:  # noqa: BLE001 — a broken test run must not block the index
            warnings.append(f"coverage failed: {exc}")
            say(f"  coverage failed: {exc}")

    say(f"writing graph to {store_file} ...")
    with connect(store_file) as conn:
        counts = timed(
            "write",
            lambda: write_graph(
                conn,
                repo_name=root.name,
                head_sha=head_sha,
                index=index,
                history=hist,
                coverage=cov,
                clear=True,
            ),
        )
    timings["total"] = round(time.perf_counter() - started, 3)
    nodes = dict(counts.get("nodes", {}))
    rels = dict(counts.get("relationships", {}))
    say(f"  {sum(nodes.values())} nodes, {sum(rels.values())} relationships in {timings['total']:.1f}s")

    return {
        "repo": root.name,
        "root": str(root),
        "store": str(store_file),
        "head_sha": head_sha,
        "nodes": nodes,
        "relationships": rels,
        "tests_passed": cov.passed if cov is not None else None,
        "warnings": warnings,
        "timings": timings,
    }
