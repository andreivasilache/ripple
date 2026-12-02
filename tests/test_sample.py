import json
import os
import re
import subprocess
import sys
from collections import Counter

import pytest

from ripple.sample import HISTORY_DIR, build_sample_repo, head_sha


def expected() -> dict:
    text = (HISTORY_DIR / "EXPECTED.md").read_text(encoding="utf-8")
    return json.loads(re.search(r"```json\n(.*?)\n```", text, re.S).group(1))


def git(repo, *args) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True, check=True).stdout


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    return build_sample_repo(tmp_path_factory.mktemp("sample") / "shop")


def test_history_has_expected_authors_and_commits(shop):
    log = git(shop, "log", "--reverse", "--format=%an|%ae|%aI|%cn|%cI").splitlines()
    assert len(log) == expected()["counts"]["commits"] == 8
    rows = [line.split("|") for line in log]
    assert {(r[0], r[1]) for r in rows} == {
        ("Alice", "alice@example.com"),
        ("Bob", "bob@example.com"),
        ("Carol", "carol@example.com"),
        ("Dave", "dave@example.com"),
    }
    # committer == author, dates in range, Dave only in early 2025
    assert all(r[0] == r[3] and r[2] == r[4] for r in rows)
    assert all("2025-03" <= r[2][:7] <= "2026-11" for r in rows)
    assert all(r[2].startswith("2025-0") for r in rows if r[0] == "Dave")
    assert rows[0][0] == "Dave"
    assert git(shop, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"
    assert git(shop, "status", "--porcelain") == ""


def test_build_is_deterministic(shop, tmp_path):
    again = build_sample_repo(tmp_path / "again")
    assert head_sha(again) == head_sha(shop) == expected()["head_sha"]


def test_shop_test_suite_passes(shop):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "COV_", "COVERAGE_"))}
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=shop, env=env, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{expected()['counts']['test_functions']} passed" in result.stdout


def test_calculate_total_blame_matches_expected(shop):
    out = git(shop, "blame", "--line-porcelain", "-L", "22,33", "HEAD", "--", "shop/pricing.py")
    authors = Counter(line[7:] for line in out.splitlines() if line.startswith("author "))
    want = {r["author"]: r["lines"] for r in expected()["reviewers"]["shop.pricing.calculate_total"]}
    assert dict(authors) == want == {"Alice": 7, "Bob": 5}
    assert (shop / "shop" / "pricing.py").read_text().splitlines()[21].startswith("def calculate_total(")


def test_overwrite_semantics(tmp_path):
    dest = tmp_path / "shop"
    dest.mkdir()
    (dest / "stray.txt").write_text("x")
    with pytest.raises(FileExistsError):
        build_sample_repo(dest)
    assert (dest / "stray.txt").exists()

    assert build_sample_repo(dest, overwrite=True) == dest
    assert not (dest / "stray.txt").exists()
    assert (dest / "shop" / "money.py").exists()

    with pytest.raises(FileExistsError):
        build_sample_repo(dest)


def test_empty_existing_dir_is_fine(tmp_path):
    dest = tmp_path / "empty"
    dest.mkdir()
    assert head_sha(build_sample_repo(dest)) == expected()["head_sha"]
