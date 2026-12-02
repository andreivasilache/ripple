"""Plain data passed between the extractors (parse, history, coverage_map) and ingest.

Naming convention (every module relies on it):
- Module names are dotted paths relative to the analysed repo root, without `.py`:
  `shop/pricing.py` -> `shop.pricing`, `shop/__init__.py` -> `shop`, `tests/test_pricing.py` -> `tests.test_pricing`.
- Qualnames are `<module>.<name>` for top-level functions/classes and `<module>.<Class>.<method>` for methods:
  `shop.pricing.calculate_total`, `shop.payments.PaymentProcessor.charge`.
  Nested functions are ignored (their calls are attributed to the enclosing function).
- Paths are POSIX, relative to the repo root.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class ModuleInfo:
    name: str
    path: str
    is_test: bool
    loc: int


@dataclass(frozen=True)
class ClassInfo:
    qualname: str
    name: str
    module: str
    lineno: int
    end_lineno: int


@dataclass(frozen=True)
class FunctionInfo:
    qualname: str
    name: str
    module: str
    class_qualname: str | None
    lineno: int  # first line of the def (decorators excluded)
    end_lineno: int
    is_test: bool  # test_* function in a test module, or test_* method of a Test* class


@dataclass(frozen=True)
class ImportEdge:
    src_module: str
    dst_module: str  # only modules inside the repo; external imports are dropped


@dataclass(frozen=True)
class CallEdge:
    caller: str  # function qualname
    callee: str  # function qualname; calls to `SomeClass(...)` resolve to `SomeClass.__init__` if it exists
    lineno: int


@dataclass(frozen=True)
class InheritsEdge:
    child: str  # class qualname
    parent: str  # class qualname, repo-internal only


@dataclass
class CodeIndex:
    """Static structure of the repo, produced by `ripple.parse.parse_repo`."""

    modules: list[ModuleInfo] = field(default_factory=list)
    classes: list[ClassInfo] = field(default_factory=list)
    functions: list[FunctionInfo] = field(default_factory=list)
    imports: list[ImportEdge] = field(default_factory=list)
    calls: list[CallEdge] = field(default_factory=list)  # deduplicated on (caller, callee), first lineno kept
    inherits: list[InheritsEdge] = field(default_factory=list)


@dataclass(frozen=True)
class CommitInfo:
    sha: str
    author_name: str
    author_email: str
    date: datetime  # author date, timezone-aware
    message: str  # subject line only
    files: tuple[str, ...]  # paths touched (added/modified), POSIX, repo-relative; .py only


@dataclass(frozen=True)
class BlameEntry:
    function: str  # function qualname
    sha: str  # commit that last changed these lines
    lines: int  # number of lines of the function body (lineno..end_lineno) attributed to that commit


@dataclass
class History:
    """Git history, produced by `ripple.history.read_history`."""

    commits: list[CommitInfo] = field(default_factory=list)
    blame: list[BlameEntry] = field(default_factory=list)


@dataclass(frozen=True)
class CoverageEdge:
    test: str  # test function qualname
    function: str  # function qualname whose lines ran during that test (tests themselves excluded)
    lines: int  # number of distinct lines of `function` executed


@dataclass
class CoverageMap:
    """Dynamic test -> function links, produced by `ripple.coverage_map.measure_coverage`."""

    edges: list[CoverageEdge] = field(default_factory=list)
    passed: bool = True  # whether the test run succeeded
