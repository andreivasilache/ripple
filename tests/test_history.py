import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from ripple.history import read_history
from ripple.model import CodeIndex, FunctionInfo, ModuleInfo

ALICE = ("Alice Smith", "alice@example.com")
BOB = ("Bob Jones", "bob@example.com")
CAROL = ("Carol White", "carol@example.com")

CALC_V1 = """\
def calculate_total(items):
    total = 0
    for item in items:
        total += item
    tax = total * 0.1
    total += tax
    total = round(total, 2)
    if total < 0:
        total = 0
    return total


def helper(x):
    return x + 1
"""

# Bob rewrites the second half (lines 6-10) of calculate_total.
CALC_V2 = """\
def calculate_total(items):
    total = 0
    for item in items:
        total += item
    tax = total * 0.1
    total = total + tax
    total = round(total, 3)
    if total <= 0:
        return 0
    return float(total)


def helper(x):
    return x + 1
"""


def git(cwd: Path, *args: str, author=ALICE, date="2024-01-01T10:00:00+02:00") -> str:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(cwd),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": author[0],
        "GIT_AUTHOR_EMAIL": author[1],
        "GIT_AUTHOR_DATE": date,
        "GIT_COMMITTER_NAME": author[0],
        "GIT_COMMITTER_EMAIL": author[1],
        "GIT_COMMITTER_DATE": date,
    }
    proc = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main", *args],
        cwd=cwd, env=env, capture_output=True, text=True, check=True,
    )
    return proc.stdout.strip()


def commit_all(cwd: Path, message: str, **kw) -> str:
    git(cwd, "add", "-A", **kw)
    git(cwd, "commit", "-q", "-m", message, **kw)
    return git(cwd, "rev-parse", "HEAD")


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def calc_index() -> CodeIndex:
    return CodeIndex(
        modules=[
            ModuleInfo(name="pkg", path="pkg/__init__.py", is_test=False, loc=0),
            ModuleInfo(name="pkg.calc", path="pkg/calc.py", is_test=False, loc=14),
            ModuleInfo(name="pkg.fresh", path="pkg/fresh.py", is_test=False, loc=2),
        ],
        functions=[
            FunctionInfo("pkg.calc.calculate_total", "calculate_total", "pkg.calc", None, 1, 10, False),
            FunctionInfo("pkg.calc.helper", "helper", "pkg.calc", None, 13, 14, False),
            FunctionInfo("pkg.fresh.new", "new", "pkg.fresh", None, 1, 2, False),
        ],
    )


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    write(root / "pkg" / "__init__.py", "")
    write(root / "pkg" / "calc.py", CALC_V1)
    write(root / "pkg" / "old.py", "X = 1\n")
    write(root / "README.md", "shop\n")
    shas = {"init": commit_all(root, "Initial commit")}

    write(root / "pkg" / "calc.py", CALC_V2)
    write(root / "notes.txt", "tax fix\n")
    shas["bob"] = commit_all(root, "Fix tax rounding", author=BOB, date="2024-02-01T09:00:00-05:00")

    # A side branch merged with --no-ff: the merge commit itself must not be listed.
    git(root, "checkout", "-q", "-b", "docs")
    write(root / "README.md", "shop docs\n")
    shas["carol"] = commit_all(root, "Docs", author=CAROL, date="2024-02-15T12:00:00+00:00")
    git(root, "checkout", "-q", "main")
    git(root, "rm", "-q", "pkg/old.py", author=BOB, date="2024-03-01T08:00:00+00:00")
    shas["delete"] = commit_all(root, "Remove old module", author=BOB, date="2024-03-01T08:00:00+00:00")
    git(root, "merge", "-q", "--no-ff", "-m", "Merge docs", "docs", date="2024-03-02T08:00:00+00:00")
    shas["merge"] = git(root, "rev-parse", "HEAD")

    # Untracked file: indexed, but nothing to blame.
    write(root / "pkg" / "fresh.py", "def new():\n    return 1\n")
    return root, shas


def test_commits(repo):
    root, shas = repo
    history = read_history(root, calc_index())

    by_sha = {c.sha: c for c in history.commits}
    assert shas["merge"] not in by_sha
    assert [c.sha for c in history.commits] == [shas["delete"], shas["carol"], shas["bob"], shas["init"]]

    init = by_sha[shas["init"]]
    assert (init.author_name, init.author_email) == ALICE
    assert init.message == "Initial commit"
    assert init.files == ("pkg/__init__.py", "pkg/calc.py", "pkg/old.py")
    assert init.date == datetime(2024, 1, 1, 10, tzinfo=timezone(timedelta(hours=2)))
    assert init.date.tzinfo is not None

    bob = by_sha[shas["bob"]]
    assert (bob.author_name, bob.author_email) == BOB
    assert bob.files == ("pkg/calc.py",)  # notes.txt filtered out
    assert bob.date.utcoffset() == timedelta(hours=-5)

    assert by_sha[shas["carol"]].files == ()  # README only
    assert by_sha[shas["delete"]].files == ()  # deletions are not "touched" files
    assert all(isinstance(c.files, tuple) for c in history.commits)


def test_blame_per_author(repo):
    root, shas = repo
    history = read_history(root, calc_index())

    blame = {(b.function, b.sha): b.lines for b in history.blame}
    assert blame == {
        ("pkg.calc.calculate_total", shas["init"]): 5,
        ("pkg.calc.calculate_total", shas["bob"]): 5,
        ("pkg.calc.helper", shas["init"]): 2,
    }
    assert all(b.lines > 0 for b in history.blame)
    assert {b.sha for b in history.blame} <= {c.sha for c in history.commits}


def test_root_in_subdirectory(tmp_path):
    root = tmp_path / "mono"
    root.mkdir()
    git(root, "init", "-q")
    write(root / "proj" / "pkg" / "calc.py", CALC_V1)
    write(root / "other" / "x.py", "Y = 2\n")
    first = commit_all(root, "Both projects")
    write(root / "other" / "x.py", "Y = 3\n")
    commit_all(root, "Other only", author=BOB, date="2024-01-05T10:00:00+00:00")

    history = read_history(root / "proj", calc_index())

    assert [c.sha for c in history.commits] == [first]
    assert history.commits[0].files == ("pkg/calc.py",)
    assert {(b.function, b.lines) for b in history.blame} == {
        ("pkg.calc.calculate_total", 10),
        ("pkg.calc.helper", 2),
    }


def test_lines_blamed_on_merge_commit_are_listed(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    write(root / "pkg" / "calc.py", CALC_V1)
    commit_all(root, "Initial")
    git(root, "checkout", "-q", "-b", "side")
    write(root / "pkg" / "calc.py", CALC_V1.replace("return x + 1", "return x + 2"))
    commit_all(root, "Side", author=BOB, date="2024-01-02T10:00:00+00:00")
    git(root, "checkout", "-q", "main")
    write(root / "pkg" / "calc.py", CALC_V1.replace("return x + 1", "return x + 3"))
    commit_all(root, "Main", author=CAROL, date="2024-01-03T10:00:00+00:00")
    with pytest.raises(subprocess.CalledProcessError):
        git(root, "merge", "-q", "side")  # conflicts; resolved by hand below
    write(root / "pkg" / "calc.py", CALC_V1.replace("return x + 1", "return x + 5"))
    merge = commit_all(root, "Merge side", date="2024-01-04T10:00:00+00:00")

    history = read_history(root, calc_index())

    assert ("pkg.calc.helper", merge, 1) in {(b.function, b.sha, b.lines) for b in history.blame}
    assert merge in {c.sha for c in history.commits}
    assert {b.sha for b in history.blame} <= {c.sha for c in history.commits}
    assert history.commits[0].sha == merge  # still newest first


def test_not_a_git_repo(tmp_path):
    write(tmp_path / "pkg" / "calc.py", CALC_V1)
    with pytest.warns(UserWarning, match="no git history"):
        history = read_history(tmp_path, calc_index())
    assert history.commits == [] and history.blame == []


def test_repo_without_commits(tmp_path):
    git(tmp_path, "init", "-q")
    write(tmp_path / "pkg" / "calc.py", CALC_V1)
    with pytest.warns(UserWarning, match="no git history"):
        history = read_history(tmp_path, calc_index())
    assert history.commits == [] and history.blame == []


def test_git_missing(tmp_path, monkeypatch, repo):
    root, _ = repo
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    with pytest.warns(UserWarning, match="no git history"):
        history = read_history(root, calc_index())
    assert history.commits == [] and history.blame == []
