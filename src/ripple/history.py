"""Git history extractor: commits, authors, touched `.py` files and per-function blame."""

from __future__ import annotations

import os
import re
import subprocess
import warnings
from collections import Counter
from datetime import datetime
from pathlib import Path

from ripple.model import BlameEntry, CodeIndex, CommitInfo, FunctionInfo, History

# Record / field separators used in `git log --format`; they cannot appear in shas, names or dates.
_RS = "\x1e"
_FS = "\x1f"
_LOG_FORMAT = f"{_RS}%H{_FS}%an{_FS}%ae{_FS}%aI{_FS}%s"
_KEPT_STATUSES = {"A", "M", "T"}  # added, modified, type changed (deletions are not "touched" files)
_BLAME_HEADER = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64}) \d+ (\d+)(?: \d+)?$")

# Settings that would make the output depend on the user's configuration.
_GIT_CONFIG = (
    "-c", "core.quotepath=off",
    "-c", "log.showSignature=false",
    "-c", "log.follow=false",
    "-c", "color.ui=never",
)
# Variables that would point git at another repository than the one containing `root`.
_GIT_ENV_DROP = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_CEILING_DIRECTORIES",
)


class _GitError(Exception):
    pass


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_ENV_DROP}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_PAGER"] = "cat"
    return env


def _git(root: Path, *args: str) -> str:
    """Run git in `root` and return stdout; raise `_GitError` on any failure."""
    try:
        proc = subprocess.run(
            ["git", *_GIT_CONFIG, *args],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_git_env(),
            check=False,
        )
    except OSError as exc:  # git not installed, root missing, ...
        raise _GitError(str(exc)) from exc
    if proc.returncode != 0:
        raise _GitError(proc.stderr.strip() or f"git {args[0]} exited with {proc.returncode}")
    return proc.stdout


def _parse_log(output: str, prefix: str) -> list[CommitInfo]:
    """Parse `git log -z --name-status --no-renames --format=_LOG_FORMAT` output."""
    commits: list[CommitInfo] = []
    for record in output.split(_RS):
        if not record.strip("\0\n"):
            continue
        header, _, rest = record.partition("\0")
        sha, name, email, date, subject = header.split(_FS, 4)
        tokens = [t for t in rest.lstrip("\n").split("\0") if t]
        files: list[str] = []
        for status, path in zip(tokens[0::2], tokens[1::2]):
            if status[:1] not in _KEPT_STATUSES or not path.endswith(".py") or not path.startswith(prefix):
                continue
            rel = path[len(prefix):]
            if rel not in files:
                files.append(rel)
        commits.append(
            CommitInfo(
                sha=sha,
                author_name=name,
                author_email=email,
                date=datetime.fromisoformat(date),
                message=subject.strip(),
                files=tuple(files),
            )
        )
    return commits


def _log(root: Path, prefix: str, extra: list[str]) -> list[CommitInfo]:
    args = ["log", "--no-color", "--no-renames", "-z", f"--format={_LOG_FORMAT}", "--name-status", *extra]
    return _parse_log(_git(root, *args), prefix)


def _blame_lines(root: Path, path: str) -> dict[int, str]:
    """Final line number -> sha of the commit that last changed it, for `path` at HEAD.

    Boundary lines (e.g. at a shallow-clone graft) and uncommitted lines are left out.
    """
    output = _git(root, "blame", "--line-porcelain", "--root", "HEAD", "--", path)
    result: dict[int, str] = {}
    current: tuple[str, int] | None = None
    boundary = False

    def flush() -> None:
        if current is not None and not boundary and current[0].strip("0"):
            result[current[1]] = current[0]

    for line in output.splitlines():
        if line.startswith("\t"):
            flush()
            current, boundary = None, False
            continue
        match = _BLAME_HEADER.match(line)
        if match:
            current, boundary = (match.group(1), int(match.group(2))), False
        elif line == "boundary":
            boundary = True
    return result


def _blame(root: Path, prefix: str, index: CodeIndex) -> list[BlameEntry]:
    tracked = {
        p[len(prefix):]
        for p in _git(root, "ls-tree", "-r", "--full-tree", "--name-only", "-z", "HEAD").split("\0")
        if p.startswith(prefix) and p.endswith(".py")
    }
    functions_by_module: dict[str, list[FunctionInfo]] = {}
    for fn in index.functions:
        functions_by_module.setdefault(fn.module, []).append(fn)

    entries: list[BlameEntry] = []
    for module in index.modules:
        functions = functions_by_module.get(module.name)
        if not functions or module.path not in tracked:
            continue
        try:
            line_shas = _blame_lines(root, module.path)
        except _GitError as exc:
            warnings.warn(f"git blame failed for {module.path}: {exc}", stacklevel=3)
            continue
        for fn in functions:
            counts = Counter(
                line_shas[n] for n in range(fn.lineno, fn.end_lineno + 1) if n in line_shas
            )
            # Most lines first, then sha, so the output is deterministic.
            for sha, lines in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
                entries.append(BlameEntry(function=fn.qualname, sha=sha, lines=lines))
    return entries


def read_history(root: Path, index: CodeIndex) -> History:
    """Read non-merge commits touching `root` and blame every indexed function at HEAD.

    Returns an empty `History` (with a warning) when `root` is not in a git work tree,
    git is unavailable, or the repository has no commits yet.
    """
    root = Path(root).resolve()
    try:
        if _git(root, "rev-parse", "--is-inside-work-tree").strip() != "true":
            raise _GitError("not inside a work tree")
        prefix = _git(root, "rev-parse", "--show-prefix").strip()
        _git(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    except _GitError as exc:
        warnings.warn(f"no git history available for {root}: {exc}", stacklevel=2)
        return History()

    pathspec = ["--", "."] if prefix else []
    commits = _log(root, prefix, ["--no-merges", "HEAD", *pathspec])
    blame = _blame(root, prefix, index)

    # Lines can be blamed on a merge commit (conflict resolution); make sure it is listed too.
    known = {c.sha for c in commits}
    missing = sorted({b.sha for b in blame} - known)
    if missing:
        commits += _log(root, prefix, ["--no-walk=unsorted", "--diff-merges=first-parent", *missing])
    commits.sort(key=lambda c: c.date, reverse=True)  # stable: git order is kept for equal dates
    return History(commits=commits, blame=blame)
