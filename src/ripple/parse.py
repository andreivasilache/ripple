"""Static structure of a Python repo, extracted with the stdlib `ast` module.

`parse_repo(root)` walks every `*.py` file under `root` and returns a `CodeIndex`
(see `ripple.model` for the naming conventions). It works in two passes:

1. collect modules, top-level classes, functions/methods and per-module name bindings
   (local definitions and imports);
2. resolve import edges, base classes and call sites against what pass 1 collected.

Call resolution is deliberately conservative: only calls that can be tied to a function
defined in the repo produce an edge (local names, imports, `self.`/`cls.`/`super()`,
`ClassName(...)` -> `__init__`, `ClassName.method`, and a one-function local variable
heuristic `x = ClassName(...); x.method()`). Everything dynamic is ignored.
"""

from __future__ import annotations

import ast
import fnmatch
import os
import tokenize
import warnings
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from ripple.model import (
    CallEdge,
    ClassInfo,
    CodeIndex,
    FunctionInfo,
    ImportEdge,
    InheritsEdge,
    ModuleInfo,
)

DEFAULT_EXCLUDES: tuple[str, ...] = (
    ".git",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "build",
    "dist",
    "__pycache__",
    "site-packages",
    ".tox",
    ".eggs",
)

_MAX_REEXPORT_DEPTH = 8

# Resolution targets: ("mod", dotted_name) | ("cls", qualname) | ("fn", qualname)
Target = tuple[str, str]
# Name bindings: ("mod", name) | ("sym", module, attr) | ("def", qualname)
Binding = tuple[str, ...]

FuncNode = ast.FunctionDef | ast.AsyncFunctionDef


@dataclass
class _Module:
    name: str
    path: str
    is_package: bool
    is_test: bool
    tree: ast.Module
    bindings: dict[str, Binding] = field(default_factory=dict)  # module-level names


@dataclass
class _Class:
    qualname: str
    module: str
    node: ast.ClassDef
    methods: dict[str, str] = field(default_factory=dict)  # name -> qualname
    bases: list[str] = field(default_factory=list)  # repo class qualnames, in base order


@dataclass
class _Function:
    qualname: str
    module: str
    class_qualname: str | None
    node: FuncNode


def parse_repo(root: Path, exclude: Iterable[str] = DEFAULT_EXCLUDES) -> CodeIndex:
    """Parse every Python file under `root` into a `CodeIndex` (sorted, deterministic)."""
    return _Parser(Path(root), tuple(exclude)).run()


# ---------------------------------------------------------------------------
# File discovery and naming


def _iter_py_files(root: Path, exclude: tuple[str, ...]) -> Iterator[Path]:
    """Yield `*.py` files under `root` in sorted order, pruning excluded and hidden dirs."""

    def skipped(name: str) -> bool:
        return name.startswith(".") or any(fnmatch.fnmatch(name, pat) for pat in exclude)

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not skipped(d))
        for fname in sorted(filenames):
            if fname.endswith(".py") and not fname.startswith("."):
                yield Path(dirpath) / fname


def _module_name(rel: Path) -> str:
    """`a/b.py` -> `a.b`, `a/__init__.py` -> `a` (empty for a root `__init__.py`)."""
    parts = list(rel.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _is_test_path(rel: Path) -> bool:
    """Test module: under a `tests`/`test` dir, or named `test_*.py`, `*_test.py`, `conftest.py`."""
    name = rel.name
    if any(part in ("tests", "test") for part in rel.parts[:-1]):
        return True
    return name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"


def _read_source(path: Path) -> str:
    """Read a source file honouring PEP 263 encoding cookies."""
    with tokenize.open(path) as fh:
        return fh.read()


def _iter_scope_nodes(nodes: Iterable[ast.AST]) -> Iterator[ast.AST]:
    """Walk statements of one scope (incl. nested if/try/with), not entering defs or classes."""
    for node in nodes:
        yield node
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda):
            continue
        yield from _iter_scope_nodes(ast.iter_child_nodes(node))


# ---------------------------------------------------------------------------
# Parser


class _Parser:
    def __init__(self, root: Path, exclude: tuple[str, ...]) -> None:
        self.root = root
        self.exclude = exclude
        self.modules: dict[str, _Module] = {}
        self.module_infos: list[ModuleInfo] = []
        self.classes: dict[str, _Class] = {}
        self.functions: dict[str, _Function] = {}
        self.function_infos: list[FunctionInfo] = []
        self.class_infos: list[ClassInfo] = []
        self.packages: set[str] = set()  # every module name and every dotted prefix of one

    def run(self) -> CodeIndex:
        for path in _iter_py_files(self.root, self.exclude):
            self._collect_module(path)
        for mod in self.modules.values():
            self._collect_bindings(mod)
        for cls in self.classes.values():
            self._resolve_bases(cls)

        imports = sorted(
            {edge for mod in self.modules.values() for edge in self._import_edges(mod)},
            key=lambda e: (e.src_module, e.dst_module),
        )
        inherits = sorted(
            {InheritsEdge(cls.qualname, base) for cls in self.classes.values() for base in cls.bases},
            key=lambda e: (e.child, e.parent),
        )
        calls: dict[tuple[str, str], int] = {}
        for fn in self.functions.values():
            for callee, lineno in self._call_sites(fn):
                key = (fn.qualname, callee)
                if key not in calls or lineno < calls[key]:
                    calls[key] = lineno

        return CodeIndex(
            modules=sorted(self.module_infos, key=lambda m: m.name),
            classes=sorted(self.class_infos, key=lambda c: c.qualname),
            functions=sorted(self.function_infos, key=lambda f: f.qualname),
            imports=imports,
            calls=[CallEdge(c, d, ln) for (c, d), ln in sorted(calls.items())],
            inherits=inherits,
        )

    # -- pass 1 ---------------------------------------------------------------

    def _collect_module(self, path: Path) -> None:
        rel = path.relative_to(self.root)
        try:
            source = _read_source(path)
            tree = ast.parse(source, filename=str(path))
        except (SyntaxError, UnicodeDecodeError, ValueError) as exc:
            warnings.warn(f"ripple.parse: skipping {rel.as_posix()}: {exc}", stacklevel=2)
            return

        name = _module_name(rel)
        if not name:
            warnings.warn(f"ripple.parse: skipping {rel.as_posix()}: no module name at repo root", stacklevel=2)
            return
        if name in self.modules:
            warnings.warn(f"ripple.parse: skipping {rel.as_posix()}: duplicate module {name}", stacklevel=2)
            return

        is_test = _is_test_path(rel)
        mod = _Module(name, rel.as_posix(), rel.name == "__init__.py", is_test, tree)
        self.modules[name] = mod
        self.module_infos.append(ModuleInfo(name, mod.path, is_test, len(source.splitlines())))
        parts = name.split(".")
        self.packages.update(".".join(parts[:i]) for i in range(1, len(parts) + 1))

        for node in tree.body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                self._add_function(mod, node, None)
            elif isinstance(node, ast.ClassDef):
                qual = f"{name}.{node.name}"
                cls = _Class(qual, name, node)
                self.classes[qual] = cls
                self.class_infos.append(ClassInfo(qual, node.name, name, node.lineno, node.end_lineno or node.lineno))
                for item in node.body:
                    if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                        cls.methods[item.name] = self._add_function(mod, item, cls)

    def _add_function(self, mod: _Module, node: FuncNode, cls: _Class | None) -> str:
        owner = cls.qualname if cls else mod.name
        qual = f"{owner}.{node.name}"
        if cls is None:
            is_test = mod.is_test and node.name.startswith("test")
        else:
            is_test = mod.is_test and node.name.startswith("test") and cls.node.name.startswith("Test")
        if qual not in self.functions:
            self.function_infos.append(
                FunctionInfo(
                    qualname=qual,
                    name=node.name,
                    module=mod.name,
                    class_qualname=cls.qualname if cls else None,
                    lineno=node.lineno,
                    end_lineno=node.end_lineno or node.lineno,
                    is_test=is_test,
                )
            )
        # A redefinition shadows the earlier one for resolution; the node keeps the first lines.
        self.functions[qual] = _Function(qual, mod.name, cls.qualname if cls else None, node)
        return qual

    def _collect_bindings(self, mod: _Module) -> None:
        """Module-level names, in source order (later bindings win)."""
        top_level = {id(node) for node in mod.tree.body}
        for node in _iter_scope_nodes(mod.tree.body):
            if isinstance(node, ast.Import | ast.ImportFrom):
                mod.bindings.update(self._import_bindings(mod, node))
            elif id(node) in top_level and isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                mod.bindings[node.name] = ("def", f"{mod.name}.{node.name}")

    # -- imports ----------------------------------------------------------------

    def _from_base(self, mod: _Module, node: ast.ImportFrom) -> str | None:
        """Absolute module named by `from X import ...` (handles relative levels)."""
        if not node.level:
            return node.module
        package = mod.name if mod.is_package else mod.name.rpartition(".")[0]
        parts = package.split(".") if package else []
        if node.level - 1 > len(parts):
            return None
        base = parts[: len(parts) - (node.level - 1)]
        if node.module:
            base.append(node.module)
        return ".".join(base) or None

    def _import_bindings(self, mod: _Module, node: ast.Import | ast.ImportFrom) -> dict[str, Binding]:
        out: dict[str, Binding] = {}
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    out[alias.asname] = ("mod", alias.name)
                else:
                    head = alias.name.split(".")[0]
                    out[head] = ("mod", head)
            return out
        base = self._from_base(mod, node)
        if base is None:
            return out
        for alias in node.names:
            if alias.name == "*":
                continue
            local = alias.asname or alias.name
            full = f"{base}.{alias.name}"
            out[local] = ("mod", full) if full in self.modules else ("sym", base, alias.name)
        return out

    def _repo_module(self, name: str) -> str | None:
        """Longest dotted prefix of `name` that is a repo module."""
        parts = name.split(".")
        for i in range(len(parts), 0, -1):
            cand = ".".join(parts[:i])
            if cand in self.modules:
                return cand
        return None

    def _import_edges(self, mod: _Module) -> Iterator[ImportEdge]:
        for node in ast.walk(mod.tree):
            dsts: list[str | None] = []
            if isinstance(node, ast.Import):
                dsts = [self._repo_module(alias.name) for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = self._from_base(mod, node)
                if base is None:
                    continue
                for alias in node.names:
                    full = f"{base}.{alias.name}"
                    dsts.append(full if full in self.modules else self._repo_module(base))
            for dst in dsts:
                if dst and dst != mod.name:
                    yield ImportEdge(mod.name, dst)

    # -- name resolution -------------------------------------------------------------

    def _resolve_binding(self, binding: Binding, depth: int = 0) -> Target | None:
        kind = binding[0]
        if kind == "mod":
            return ("mod", binding[1]) if binding[1] in self.packages else None
        if kind == "def":
            qual = binding[1]
            if qual in self.classes:
                return ("cls", qual)
            if qual in self.functions:
                return ("fn", qual)
            return None
        return self._module_attr(binding[1], binding[2], depth + 1)

    def _module_attr(self, module: str, attr: str, depth: int = 0) -> Target | None:
        """Resolve `module.attr`: submodule, local definition, or (re-exported) import."""
        full = f"{module}.{attr}"
        if full in self.packages:
            return ("mod", full)
        if full in self.classes:
            return ("cls", full)
        if full in self.functions:
            return ("fn", full)
        mod = self.modules.get(module)
        if mod is None or depth > _MAX_REEXPORT_DEPTH:
            return None
        binding = mod.bindings.get(attr)
        if binding is None or binding[0] == "def":
            return None
        return self._resolve_binding(binding, depth)

    def _resolve_expr(self, expr: ast.expr, scope: dict[str, Binding]) -> Target | None:
        """Resolve a `Name` / dotted `Attribute` chain to a repo module, class or function."""
        if isinstance(expr, ast.Name):
            binding = scope.get(expr.id)
            return self._resolve_binding(binding) if binding else None
        if isinstance(expr, ast.Attribute):
            owner = self._resolve_expr(expr.value, scope)
            if owner is None:
                return None
            if owner[0] == "mod":
                return self._module_attr(owner[1], expr.attr)
            if owner[0] == "cls":
                method = self._find_method(owner[1], expr.attr)
                return ("fn", method) if method else None
        return None

    def _find_method(self, cls_qual: str, name: str, *, skip_self: bool = False) -> str | None:
        """Method `name` on the class or its repo bases (depth-first, in base order)."""
        seen: set[str] = set()

        def visit(qual: str, include: bool) -> str | None:
            if qual in seen:
                return None
            seen.add(qual)
            cls = self.classes.get(qual)
            if cls is None:
                return None
            if include and name in cls.methods:
                return cls.methods[name]
            for base in cls.bases:
                found = visit(base, True)
                if found:
                    return found
            return None

        return visit(cls_qual, not skip_self)

    def _resolve_bases(self, cls: _Class) -> None:
        mod = self.modules[cls.module]
        for base in cls.node.bases:
            target = self._resolve_expr(base, mod.bindings)
            if target and target[0] == "cls" and target[1] != cls.qualname and target[1] not in cls.bases:
                cls.bases.append(target[1])

    # -- calls ---------------------------------------------------------------------

    def _call_sites(self, fn: _Function) -> Iterator[tuple[str, int]]:
        mod = self.modules[fn.module]
        body_nodes = [n for stmt in fn.node.body for n in ast.walk(stmt)]

        # Imports inside the function (or nested functions) extend the module scope.
        scope = dict(mod.bindings)
        for node in body_nodes:
            if isinstance(node, ast.Import | ast.ImportFrom):
                scope.update(self._import_bindings(mod, node))
        # Parameters shadow module-level names (`def f(money): money.x()` is unknown).
        args = fn.node.args
        for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
            if arg is not None:
                scope.pop(arg.arg, None)

        # Local variable heuristic: `x = ClassName(...)` -> x is a ClassName (unless ambiguous).
        var_types: dict[str, str | None] = {}
        for node in body_nodes:
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target, value = node.targets[0], node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                target, value = node.target, node.value
            else:
                continue
            if not isinstance(target, ast.Name):
                continue
            cls = self._instantiated_class(value, scope)
            if target.id in var_types and var_types[target.id] != cls:
                var_types[target.id] = None
            else:
                var_types[target.id] = cls

        for node in body_nodes:
            if isinstance(node, ast.Call):
                callee = self._resolve_call(node.func, fn, scope, var_types)
                if callee:
                    yield callee, node.lineno

    def _instantiated_class(self, value: ast.expr, scope: dict[str, Binding]) -> str | None:
        if isinstance(value, ast.Call):
            target = self._resolve_expr(value.func, scope)
            if target and target[0] == "cls":
                return target[1]
        return None

    def _resolve_call(
        self,
        func: ast.expr,
        fn: _Function,
        scope: dict[str, Binding],
        var_types: dict[str, str | None],
    ) -> str | None:
        if isinstance(func, ast.Attribute):
            value = func.value
            if isinstance(value, ast.Name):
                if value.id in var_types:
                    cls = var_types[value.id]
                    return self._find_method(cls, func.attr) if cls else None
                if value.id in ("self", "cls") and fn.class_qualname:
                    return self._find_method(fn.class_qualname, func.attr)
            if (
                isinstance(value, ast.Call)
                and isinstance(value.func, ast.Name)
                and value.func.id == "super"
                and fn.class_qualname
            ):
                return self._find_method(fn.class_qualname, func.attr, skip_self=True)
            cls = self._instantiated_class(value, scope)
            if cls:
                return self._find_method(cls, func.attr)

        target = self._resolve_expr(func, scope)
        if target is None:
            return None
        if target[0] == "fn":
            return target[1]
        if target[0] == "cls":
            return self._find_method(target[1], "__init__")
        return None
