import textwrap
import warnings
from pathlib import Path

import pytest

from ripple.model import CallEdge, ImportEdge, InheritsEdge
from ripple.parse import parse_repo

PROJECT_SRC = Path(__file__).resolve().parents[1] / "src"


def write_repo(root: Path, files: dict[str, str]) -> Path:
    for rel, source in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source).lstrip("\n"))
    return root


def call_pairs(index) -> set[tuple[str, str]]:
    return {(c.caller, c.callee) for c in index.calls}


def callees_of(index, caller: str) -> set[str]:
    return {c.callee for c in index.calls if c.caller == caller}


def import_pairs(index) -> set[tuple[str, str]]:
    return {(e.src_module, e.dst_module) for e in index.imports}


SHOP = {
    "shop/__init__.py": """
        from .money import round_money
    """,
    "shop/money.py": """
        def round_money(x):
            return round(x, 2)


        def to_cents(x):
            return int(round_money(x) * 100)
    """,
    "shop/pricing.py": """
        import math

        from . import money
        from .money import round_money as rm
        from shop.models import Item


        def subtotal(items):
            return sum(i.price for i in items)


        def calculate_total(items, tax):
            total = subtotal(items)
            item = Item("x", 1)
            item.describe()
            return rm(total * (1 + tax)) + money.to_cents(0) + math.floor(1)
    """,
    "shop/models.py": """
        class Base:
            def __init__(self, name):
                self.name = name

            def describe(self):
                return self.label()

            def label(self):
                return self.name


        class Item(Base):
            def __init__(self, name, price):
                super().__init__(name)
                self.price = price

            def label(self):
                return f"{super().label()} @ {self.price}"

            @classmethod
            def free(cls, name):
                return cls.make(name)

            @classmethod
            def make(cls, name):
                return cls(name, 0)


        class NoInit:
            def go(self):
                return 1
    """,
    "shop/report.py": """
        import shop.money
        import shop.money as m
        import shop.models

        from shop.models import Item, NoInit
        from shop import pricing


        def run():
            a = shop.money.round_money(1)
            b = m.to_cents(2)
            item = shop.models.Item("a", 1)
            item.label()
            Item("b", 2).describe()
            NoInit()
            NoInit().go()
            pricing.calculate_total([], 0.1)
            Item.free("c")
            return a, b


        def dynamic(obj, name, m):
            getattr(obj, name)()
            obj.label()
            m.round_money(1)  # parameter shadows the module alias
            print("x")
            unknown_fn()


        def nested():
            def inner():
                return shop.money.round_money(3)

            return inner()


        def late_import():
            from shop.money import to_cents

            return to_cents(1)


        def dedupe():
            m.round_money(1)
            m.round_money(2)
            m.round_money(3)


        LEVEL = m.round_money(5)


        class Holder:
            VALUE = m.round_money(6)
    """,
}


@pytest.fixture
def shop_index(tmp_path):
    return parse_repo(write_repo(tmp_path, SHOP))


def test_modules_and_naming(shop_index):
    mods = {m.name: m for m in shop_index.modules}
    assert set(mods) == {"shop", "shop.money", "shop.pricing", "shop.models", "shop.report"}
    assert mods["shop"].path == "shop/__init__.py"
    assert mods["shop.money"].path == "shop/money.py"
    assert mods["shop.money"].loc == 6
    assert not any(m.is_test for m in mods.values())
    assert [m.name for m in shop_index.modules] == sorted(mods)


def test_classes_and_functions(shop_index):
    classes = {c.qualname: c for c in shop_index.classes}
    assert set(classes) == {"shop.models.Base", "shop.models.Item", "shop.models.NoInit", "shop.report.Holder"}
    assert classes["shop.models.Item"].module == "shop.models"

    funcs = {f.qualname: f for f in shop_index.functions}
    assert funcs["shop.models.Item.label"].class_qualname == "shop.models.Item"
    assert funcs["shop.money.round_money"].class_qualname is None
    # nested functions are not nodes
    assert "shop.report.nested.inner" not in funcs
    assert not any(f.qualname.endswith("inner") for f in shop_index.functions)
    # decorators are excluded from lineno
    free = funcs["shop.models.Item.free"]
    assert free.lineno == 21 and free.end_lineno == 22
    assert [f.qualname for f in shop_index.functions] == sorted(funcs)


def test_imports_relative_aliased_and_external(shop_index):
    edges = import_pairs(shop_index)
    assert ("shop", "shop.money") in edges
    assert ("shop.pricing", "shop.money") in edges  # `from . import money` and `from .money import ...`
    assert ("shop.pricing", "shop.models") in edges
    assert ("shop.report", "shop.money") in edges
    assert ("shop.report", "shop.models") in edges
    assert ("shop.report", "shop.pricing") in edges  # `from shop import pricing` -> submodule
    assert not any(dst == "math" for _, dst in edges)
    assert not any(src == dst for src, dst in edges)
    assert len(shop_index.imports) == len(edges)  # deduplicated
    assert shop_index.imports == sorted(shop_index.imports, key=lambda e: (e.src_module, e.dst_module))


def test_inheritance(shop_index):
    assert shop_index.inherits == [InheritsEdge("shop.models.Item", "shop.models.Base")]


def test_local_and_imported_calls(shop_index):
    assert callees_of(shop_index, "shop.money.to_cents") == {"shop.money.round_money"}
    assert callees_of(shop_index, "shop.pricing.calculate_total") == {
        "shop.pricing.subtotal",  # local function
        "shop.money.round_money",  # `from .money import round_money as rm`
        "shop.money.to_cents",  # `from . import money; money.to_cents()`
        "shop.models.Item.__init__",  # `Item(...)`
        "shop.models.Base.describe",  # local variable heuristic, inherited method
    }


def test_module_alias_and_dotted_calls(shop_index):
    assert callees_of(shop_index, "shop.report.run") == {
        "shop.money.round_money",  # shop.money.round_money()
        "shop.money.to_cents",  # m.to_cents()
        "shop.models.Item.__init__",  # shop.models.Item(...)
        "shop.models.Item.label",  # item = shop.models.Item(...); item.label()
        "shop.models.Base.describe",  # Item(...).describe() (chained, inherited)
        "shop.models.NoInit.go",  # NoInit().go(); NoInit() alone has no __init__ -> no edge
        "shop.pricing.calculate_total",  # `from shop import pricing`
        "shop.models.Item.free",  # ClassName.method()
    }


def test_self_super_and_cls(shop_index):
    pairs = call_pairs(shop_index)
    assert ("shop.models.Base.describe", "shop.models.Base.label") in pairs  # self.label() on own class
    assert ("shop.models.Item.__init__", "shop.models.Base.__init__") in pairs  # super().__init__()
    assert ("shop.models.Item.label", "shop.models.Base.label") in pairs  # super().label()
    assert ("shop.models.Item.free", "shop.models.Item.make") in pairs  # cls.make()
    # cls(...) is not resolved
    assert callees_of(shop_index, "shop.models.Item.make") == set()


def test_inherited_self_call(tmp_path):
    index = parse_repo(
        write_repo(
            tmp_path,
            {
                "pkg/base.py": """
                    class A:
                        def helper(self):
                            return 1


                    class B(A):
                        pass
                """,
                "pkg/child.py": """
                    from pkg import base
                    from pkg.base import B


                    class C(B):
                        def run(self):
                            return self.helper()


                    class D(base.A):
                        def helper(self):
                            return self.missing()

                        def run(self):
                            return self.helper()
                """,
            },
        )
    )
    pairs = call_pairs(index)
    assert ("pkg.child.C.run", "pkg.base.A.helper") in pairs  # inherited through B
    assert ("pkg.child.D.run", "pkg.child.D.helper") in pairs  # own method wins
    assert callees_of(index, "pkg.child.D.helper") == set()
    assert set(index.inherits) == {
        InheritsEdge("pkg.base.B", "pkg.base.A"),
        InheritsEdge("pkg.child.C", "pkg.base.B"),
        InheritsEdge("pkg.child.D", "pkg.base.A"),  # `module.Class` base
    }


def test_dynamic_and_external_calls_produce_no_edges(shop_index):
    assert callees_of(shop_index, "shop.report.dynamic") == set()


def test_nested_function_calls_attributed_to_enclosing(shop_index):
    assert callees_of(shop_index, "shop.report.nested") == {"shop.money.round_money"}


def test_function_level_import(shop_index):
    assert callees_of(shop_index, "shop.report.late_import") == {"shop.money.to_cents"}


def test_dedupe_keeps_first_lineno(shop_index):
    edges = [c for c in shop_index.calls if c.caller == "shop.report.dedupe"]
    assert edges == [CallEdge("shop.report.dedupe", "shop.money.round_money", 44)]


def test_module_and_class_level_calls_ignored(shop_index):
    callers = {c.caller for c in shop_index.calls}
    assert all(c in {f.qualname for f in shop_index.functions} for c in callers)
    assert not any(c.lineno in (49, 53) for c in shop_index.calls if c.caller.startswith("shop.report"))


def test_calls_sorted_and_unique(shop_index):
    keys = [(c.caller, c.callee) for c in shop_index.calls]
    assert keys == sorted(keys)
    assert len(keys) == len(set(keys))
    funcs = {f.qualname for f in shop_index.functions}
    assert all(c.callee in funcs for c in shop_index.calls)


def test_reexport_through_init(tmp_path):
    index = parse_repo(
        write_repo(
            tmp_path,
            {
                "lib/__init__.py": "from .core import helper\n",
                "lib/core.py": "def helper():\n    return 1\n",
                "app.py": """
                    import lib
                    from lib import helper


                    def main():
                        helper()
                        lib.helper()
                """,
            },
        )
    )
    assert callees_of(index, "app.main") == {"lib.core.helper"}
    assert import_pairs(index) == {("lib", "lib.core"), ("app", "lib")}


def test_parent_relative_import_and_namespace_dir(tmp_path):
    # `nsp` has no __init__.py anywhere: modules are still named by path.
    index = parse_repo(
        write_repo(
            tmp_path,
            {
                "nsp/util.py": "def f():\n    return 1\n",
                "nsp/sub/deep.py": """
                    from ..util import f
                    from .. import util


                    def g():
                        return f() + util.f()
                """,
            },
        )
    )
    assert {m.name for m in index.modules} == {"nsp.util", "nsp.sub.deep"}
    assert import_pairs(index) == {("nsp.sub.deep", "nsp.util")}
    assert callees_of(index, "nsp.sub.deep.g") == {"nsp.util.f"}


def test_import_cycle(tmp_path):
    index = parse_repo(
        write_repo(
            tmp_path,
            {
                "a.py": "import b\n\n\ndef fa():\n    return b.fb()\n",
                "b.py": "from a import fa\n\n\ndef fb():\n    return 1\n\n\ndef call():\n    return fa()\n",
            },
        )
    )
    assert index.imports == [ImportEdge("a", "b"), ImportEdge("b", "a")]
    assert call_pairs(index) == {("a.fa", "b.fb"), ("b.call", "a.fa")}


def test_self_import_is_dropped(tmp_path):
    index = parse_repo(write_repo(tmp_path, {"pkg/__init__.py": "from . import x\nx = 1\n"}))
    assert index.imports == []


def test_test_detection(tmp_path):
    index = parse_repo(
        write_repo(
            tmp_path,
            {
                "app/core.py": "def test_like():\n    pass\n\n\nclass TestThing:\n    def test_a(self):\n        pass\n",
                "tests/test_core.py": """
                    from app.core import test_like


                    def helper():
                        pass


                    def test_one():
                        test_like()


                    async def test_async():
                        pass


                    class TestCore:
                        def test_method(self):
                            helper()

                        def setup_method(self):
                            pass


                    class Helper:
                        def test_not_really(self):
                            pass
                """,
                "app/core_test.py": "def test_x():\n    pass\n",
                "app/test_util.py": "def test_y():\n    pass\n",
                "conftest.py": "def fixture():\n    pass\n",
                "test/helpers.py": "def test_z():\n    pass\n",
            },
        )
    )
    mods = {m.name: m.is_test for m in index.modules}
    assert mods == {
        "app.core": False,
        "tests.test_core": True,
        "app.core_test": True,
        "app.test_util": True,
        "conftest": True,
        "test.helpers": True,
    }
    tests = {f.qualname for f in index.functions if f.is_test}
    assert tests == {
        "tests.test_core.test_one",
        "tests.test_core.test_async",
        "tests.test_core.TestCore.test_method",
        "app.core_test.test_x",
        "app.test_util.test_y",
        "test.helpers.test_z",
    }
    assert ("tests.test_core.test_one", "app.core.test_like") in call_pairs(index)
    assert ("tests.test_core.TestCore.test_method", "tests.test_core.helper") in call_pairs(index)


def test_syntax_error_file_skipped(tmp_path):
    write_repo(tmp_path, {"good.py": "def ok():\n    return 1\n", "bad.py": "def broken(:\n"})
    (tmp_path / "latin.py").write_bytes(b"x = '\xff\xfe'\n")
    with pytest.warns(UserWarning) as record:
        index = parse_repo(tmp_path)
    messages = " ".join(str(w.message) for w in record)
    assert "bad.py" in messages and "latin.py" in messages
    assert [m.name for m in index.modules] == ["good"]


def test_excluded_and_hidden_dirs(tmp_path):
    files = {"pkg/mod.py": "def f():\n    pass\n"}
    for d in (".venv", "venv", "node_modules", "build", "dist", "__pycache__", ".hidden", ".git", "x/site-packages"):
        files[f"{d}/junk.py"] = "def junk():\n    pass\n"
    index = parse_repo(write_repo(tmp_path, files))
    assert [m.name for m in index.modules] == ["pkg.mod"]

    custom = parse_repo(tmp_path, exclude=("pkg",))
    assert "pkg.mod" not in {m.name for m in custom.modules}
    assert "venv.junk" in {m.name for m in custom.modules}


def test_deterministic(tmp_path):
    write_repo(tmp_path, SHOP)
    assert parse_repo(tmp_path) == parse_repo(tmp_path)


def test_parses_own_source():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # sibling modules may be mid-edit; only the parser must not crash
        index = parse_repo(PROJECT_SRC)
    names = {m.name for m in index.modules}
    assert {"ripple.model", "ripple.parse"} <= names
    assert "ripple.parse.parse_repo" in {f.qualname for f in index.functions}
    assert ("ripple.parse", "ripple.model") in import_pairs(index)
    assert ("ripple.parse.parse_repo", "ripple.parse._Parser.run") in call_pairs(index)
