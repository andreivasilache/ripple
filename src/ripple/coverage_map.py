"""Dynamic test -> function links: run the repo's pytest suite under coverage.py with per-test contexts."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import tempfile
import warnings
from collections import defaultdict
from pathlib import Path

from coverage import CoverageData

from ripple.model import CodeIndex, CoverageEdge, CoverageMap, FunctionInfo

# Directories under the repo root that hold installed code, not the repo's own sources.
_OMIT_DIRS = (".venv", "venv", ".tox", ".nox", "site-packages", "node_modules", ".git")
_NO_TESTS_COLLECTED = 5  # pytest exit code


def _write_rcfile(path: Path, root: Path, data_file: Path) -> None:
    def esc(value: object) -> str:  # coverage expands $VARS in config values
        return str(value).replace("$", "$$")

    omit = "".join(f"\n    {esc(root)}/{d}/*" for d in _OMIT_DIRS)
    path.write_text(
        "[run]\n"
        "dynamic_context = test_function\n"
        f"source = {esc(root)}\n"
        f"data_file = {esc(data_file)}\n"
        "relative_files = True\n"
        "branch = False\n"
        f"omit ={omit}\n",
        encoding="utf-8",
    )


def _run_env(root: Path) -> dict[str, str]:
    # COVERAGE_* variables (COVERAGE_FILE, COVERAGE_CONTEXT, COVERAGE_PROCESS_START, ...) would override our rc file.
    env = {k: v for k, v in os.environ.items() if not k.startswith("COVERAGE_")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"  # no __pycache__ left inside the analysed repo
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(root), env.get("PYTHONPATH", "")) if p)
    return env


def _tail(text: str, lines: int = 15) -> str:
    return "\n".join(text.strip().splitlines()[-lines:])


def _body_starts(root: Path, path: str) -> dict[int, int]:
    """`def` line -> first body line, for every function in the file.

    Lines before the body (the `def` line, multi-line signatures with defaults) execute when the
    function is *defined*, e.g. when a test imports a module lazily, so they must not count as a call.
    """
    try:
        tree = ast.parse((root / path).read_text(encoding="utf-8"), filename=path)
    except (OSError, SyntaxError, ValueError):
        return {}
    return {
        node.lineno: node.body[0].lineno
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _line_owners(root: Path, path: str, functions: list[FunctionInfo]) -> dict[int, FunctionInfo]:
    """Line -> innermost indexed function whose body contains it."""
    starts = _body_starts(root, path)
    owners: dict[int, FunctionInfo] = {}
    # Widest ranges first, so inner functions (methods of nested classes, ...) overwrite outer ones.
    for fn in sorted(functions, key=lambda f: (f.lineno - f.end_lineno, f.lineno)):
        first = starts.get(fn.lineno, fn.lineno + 1 if fn.end_lineno > fn.lineno else fn.lineno)
        for line in range(first, fn.end_lineno + 1):
            owners[line] = fn
    return owners


def _normalize(filename: str, root: Path) -> str | None:
    """Coverage file name -> POSIX path relative to root, or None if outside root."""
    path = Path(filename)
    if path.is_absolute():
        try:
            path = path.resolve().relative_to(root)
        except ValueError:
            return None
    return Path(os.path.normpath(path)).as_posix()


class _ContextResolver:
    """Map coverage `test_function` contexts to indexed test qualnames.

    Contexts are `<runtime module>.<function>` or `<runtime module>.<Class>.<method>`, where the
    runtime module depends on pytest's import mode (`test_calc.test_add` for a rootdir-inserted
    `tests/test_calc.py`, `tests.test_calc.test_add` for a package). So a context matches a test
    whose qualname ends with it; ties are broken by which test's own lines ran under the context.
    """

    def __init__(self, tests: list[FunctionInfo], module_paths: dict[str, str], lines_by_file):
        self._tests = tests
        self._module_paths = module_paths
        self._lines_by_file = lines_by_file  # path -> {line: [contexts]}
        self._cache: dict[str, str | None] = {}

    def resolve(self, context: str) -> str | None:
        if context not in self._cache:
            self._cache[context] = self._resolve(context.rsplit("|", 1)[-1])
        return self._cache[context]

    def _resolve(self, context: str) -> str | None:
        if not context:
            return None  # import / collection time
        candidates = [t for t in self._tests if t.qualname == context or t.qualname.endswith("." + context)]
        if len(candidates) > 1:
            candidates = [t for t in candidates if self._ran_under(t, context)]
        return candidates[0].qualname if len(candidates) == 1 else None

    def _ran_under(self, test: FunctionInfo, context: str) -> bool:
        lines = self._lines_by_file.get(self._module_paths.get(test.module, ""), {})
        return any(context in lines.get(n, ()) for n in range(test.lineno, test.end_lineno + 1))


def _edges(root: Path, index: CodeIndex, data: CoverageData) -> list[CoverageEdge]:
    module_paths = {m.name: m.path for m in index.modules}
    functions_by_path: dict[str, list[FunctionInfo]] = defaultdict(list)
    for fn in index.functions:
        if fn.module in module_paths:
            functions_by_path[module_paths[fn.module]].append(fn)

    lines_by_file: dict[str, dict[int, list[str]]] = {}
    for filename in data.measured_files():
        rel = _normalize(filename, root)
        if rel in functions_by_path:
            lines_by_file[rel] = data.contexts_by_lineno(filename)

    resolver = _ContextResolver([f for f in index.functions if f.is_test], module_paths, lines_by_file)
    hits: dict[tuple[str, str], set[int]] = defaultdict(set)
    for path, contexts_by_line in lines_by_file.items():
        owners = _line_owners(root, path, functions_by_path[path])
        for line, contexts in contexts_by_line.items():
            fn = owners.get(line)
            if fn is None or fn.is_test:
                continue
            for context in contexts:
                test = resolver.resolve(context)
                if test is not None:
                    hits[(test, fn.qualname)].add(line)

    return [CoverageEdge(test=t, function=f, lines=len(lines)) for (t, f), lines in sorted(hits.items())]


def measure_coverage(root: Path, index: CodeIndex, python: str | None = None, timeout: int = 900) -> CoverageMap:
    """Run `pytest` in `root` under coverage and link each test to the functions it executed.

    Never raises for a failing or broken suite: failures give `passed=False` (edges are still
    collected), and a run that cannot start or times out gives an empty map, with a warning.
    """
    root = Path(root).resolve()
    with tempfile.TemporaryDirectory(prefix="ripple-coverage-") as tmp:
        rcfile, data_file = Path(tmp) / "coveragerc", Path(tmp) / "coverage.db"
        _write_rcfile(rcfile, root, data_file)
        cmd = [
            python or sys.executable, "-m", "coverage", "run", "--rcfile", str(rcfile),
            "-m", "pytest", "-q", "-p", "no:cacheprovider",
        ]
        try:
            proc = subprocess.run(
                cmd, cwd=root, env=_run_env(root), capture_output=True, text=True, timeout=timeout, check=False
            )
        except subprocess.TimeoutExpired:
            warnings.warn(f"test suite in {root} timed out after {timeout}s; no coverage collected", stacklevel=2)
            return CoverageMap(passed=False)
        except OSError as exc:
            warnings.warn(f"could not run tests under coverage in {root}: {exc}", stacklevel=2)
            return CoverageMap(passed=False)

        output = _tail(proc.stdout + "\n" + proc.stderr)
        if proc.returncode == _NO_TESTS_COLLECTED:
            warnings.warn(f"no tests collected in {root}", stacklevel=2)
            return CoverageMap(passed=True)
        if proc.returncode != 0:
            warnings.warn(f"test suite in {root} exited with code {proc.returncode}:\n{output}", stacklevel=2)
        if not data_file.exists():
            warnings.warn(f"coverage produced no data for {root}", stacklevel=2)
            return CoverageMap(passed=False)

        data = CoverageData(basename=str(data_file))
        data.read()
        return CoverageMap(edges=_edges(root, index, data), passed=proc.returncode == 0)
