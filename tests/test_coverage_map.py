import ast
from pathlib import Path

import pytest

from ripple.coverage_map import _ContextResolver, measure_coverage
from ripple.model import CodeIndex, FunctionInfo, ModuleInfo

CALC = '''\
def add(a, b):
    return a + b


def _double(x):
    """Only reached through globals() lookup."""
    return x * 2


def apply(name, x):
    fn = globals()["_" + name]
    return fn(x)


class Box:
    def __init__(self, v):
        self.v = v

    def get(self):
        def inner():
            return self.v
        return inner()


def unused(a,
           b=1):
    return a
'''

LATE = '''\
def used():
    return 1


def never(a,
          b=2):
    return a
'''

TESTS = '''\
from pkg.calc import add, apply, Box


def helper():
    return 2


def test_add():
    assert add(1, helper()) == 3


def test_apply():
    assert apply("double", 2) == 4


def test_lazy_import():
    from pkg import late
    assert late.used() == 1


class TestBox:
    def test_get(self):
        assert Box(5).get() == 5
'''


def module_name(path: str) -> str:
    parts = path[: -len(".py")].split("/")
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def build_index(root: Path) -> CodeIndex:
    """Minimal stand-in for ripple.parse: top-level functions and class methods."""
    index = CodeIndex()
    for file in sorted(root.rglob("*.py")):
        path = file.relative_to(root).as_posix()
        name = module_name(path)
        is_test_module = file.name.startswith("test_")
        index.modules.append(ModuleInfo(name, path, is_test_module, len(file.read_text().splitlines())))
        for node in ast.parse(file.read_text()).body:
            if isinstance(node, ast.FunctionDef):
                is_test = is_test_module and node.name.startswith("test_")
                index.functions.append(
                    FunctionInfo(f"{name}.{node.name}", node.name, name, None, node.lineno, node.end_lineno, is_test)
                )
            elif isinstance(node, ast.ClassDef):
                cls = f"{name}.{node.name}"
                for item in node.body:
                    if isinstance(item, ast.FunctionDef):
                        is_test = is_test_module and node.name.startswith("Test") and item.name.startswith("test_")
                        index.functions.append(
                            FunctionInfo(f"{cls}.{item.name}", item.name, name, cls, item.lineno, item.end_lineno, is_test)
                        )
    return index


def make_repo(root: Path, tests: str = TESTS, extra: dict[str, str] | None = None) -> Path:
    files = {"pkg/__init__.py": "", "pkg/calc.py": CALC, "pkg/late.py": LATE, "tests/test_calc.py": tests}
    files.update(extra or {})
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return root


def edge_map(cov) -> dict[tuple[str, str], int]:
    return {(e.test, e.function): e.lines for e in cov.edges}


def leftovers(root: Path) -> list[str]:
    names = {"__pycache__", ".pytest_cache"}
    return [p.name for p in root.rglob("*") if p.name in names or p.name.startswith(".coverage")]


@pytest.fixture
def repo(tmp_path):
    return make_repo(tmp_path / "my repo")  # a space in the path on purpose


def test_edges(repo):
    cov = measure_coverage(repo, build_index(repo))

    assert cov.passed is True
    assert edge_map(cov) == {
        ("tests.test_calc.test_add", "pkg.calc.add"): 1,
        ("tests.test_calc.test_add", "tests.test_calc.helper"): 1,
        ("tests.test_calc.test_apply", "pkg.calc.apply"): 2,
        ("tests.test_calc.test_apply", "pkg.calc._double"): 1,  # dynamic call, invisible to static analysis
        ("tests.test_calc.test_lazy_import", "pkg.late.used"): 1,  # but not pkg.late.never (only defined)
        ("tests.test_calc.TestBox.test_get", "pkg.calc.Box.__init__"): 1,
        ("tests.test_calc.TestBox.test_get", "pkg.calc.Box.get"): 3,  # nested def counted in its parent
    }
    assert leftovers(repo) == []


def test_tests_are_never_targets(repo):
    index = build_index(repo)
    tests = {f.qualname for f in index.functions if f.is_test}

    cov = measure_coverage(repo, index)

    assert {e.test for e in cov.edges} <= tests
    assert not {e.function for e in cov.edges} & tests


def test_failing_test_still_yields_edges(tmp_path):
    root = make_repo(tmp_path, tests=TESTS + "\n\ndef test_broken():\n    assert add(2, 2) == 5\n")

    with pytest.warns(UserWarning, match="exited with code 1"):
        cov = measure_coverage(root, build_index(root))

    assert cov.passed is False
    edges = edge_map(cov)
    assert edges[("tests.test_calc.test_broken", "pkg.calc.add")] == 1
    assert edges[("tests.test_calc.test_add", "pkg.calc.add")] == 1


def test_package_tests_and_unknown_tests(tmp_path):
    # With tests/__init__.py the runtime module is `tests.test_calc`; tests missing from the index are skipped.
    root = make_repo(tmp_path, extra={"tests/__init__.py": ""})
    index = build_index(root)
    index.functions = [f for f in index.functions if f.qualname != "tests.test_calc.test_apply"]

    cov = measure_coverage(root, index)

    assert cov.passed is True
    assert {e.test for e in cov.edges} == {
        "tests.test_calc.test_add",
        "tests.test_calc.test_lazy_import",
        "tests.test_calc.TestBox.test_get",
    }


def test_no_tests(tmp_path):
    root = make_repo(tmp_path)
    (root / "tests" / "test_calc.py").unlink()

    with pytest.warns(UserWarning, match="no tests collected"):
        cov = measure_coverage(root, build_index(root))

    assert cov.edges == [] and cov.passed is True


def test_timeout(tmp_path):
    root = make_repo(tmp_path, tests="import time\n\n\ndef test_slow():\n    time.sleep(30)\n")

    with pytest.warns(UserWarning, match="timed out"):
        cov = measure_coverage(root, build_index(root), timeout=3)

    assert cov.edges == [] and cov.passed is False


def test_missing_interpreter(tmp_path):
    root = make_repo(tmp_path)
    with pytest.warns(UserWarning, match="could not run"):
        cov = measure_coverage(root, build_index(root), python=str(tmp_path / "no-python"))
    assert cov.edges == [] and cov.passed is False


def test_context_resolver_disambiguates_by_own_lines():
    a = FunctionInfo("a.tests.test_x.test_one", "test_one", "a.tests.test_x", None, 3, 4, True)
    b = FunctionInfo("b.tests.test_x.test_one", "test_one", "b.tests.test_x", None, 3, 4, True)
    resolver = _ContextResolver(
        [a, b],
        {"a.tests.test_x": "a/tests/test_x.py", "b.tests.test_x": "b/tests/test_x.py"},
        {"b/tests/test_x.py": {4: ["test_x.test_one"]}},
    )
    assert resolver.resolve("test_x.test_one") == "b.tests.test_x.test_one"
    assert resolver.resolve("tests.test_x.test_one") is None  # ambiguous and no evidence either way
    assert resolver.resolve("a.tests.test_x.test_one") == "a.tests.test_x.test_one"
    assert resolver.resolve("static|a.tests.test_x.test_one") == "a.tests.test_x.test_one"
    assert resolver.resolve("") is None
    assert resolver.resolve("test_x.test_two") is None
