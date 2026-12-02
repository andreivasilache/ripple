"""Build the deterministic `shop` demo repo from `examples/shop_history`.

A nested `.git` cannot be committed, so the demo repo's history is stored as plain
step directories and replayed here. Every commit gets fixed author/committer names,
emails and dates, git runs isolated from user/system config, and files are written
with normalised line endings, so the resulting HEAD SHA is identical on every machine.

History format (see examples/shop_history/README.md):
    steps/NN_slug/commit.json   {"author_name", "author_email", "date", "message"}
    steps/NN_slug/files/...     full contents of files added/changed in that step
    steps/NN_slug/delete.txt    optional, one repo-relative path per line to remove
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
HISTORY_DIR = REPO_ROOT / "examples" / "shop_history"


def _git_env(commit: dict | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        LC_ALL="C",
    )
    if commit is not None:
        env.update(
            GIT_AUTHOR_NAME=commit["author_name"],
            GIT_AUTHOR_EMAIL=commit["author_email"],
            GIT_AUTHOR_DATE=commit["date"],
            GIT_COMMITTER_NAME=commit["author_name"],
            GIT_COMMITTER_EMAIL=commit["author_email"],
            GIT_COMMITTER_DATE=commit["date"],
        )
    return env


def _git(repo: Path, *args: str, commit: dict | None = None) -> str:
    cmd = [
        "git",
        "-c", "commit.gpgsign=false",
        "-c", "core.autocrlf=false",
        "-c", "init.defaultBranch=main",
        *args,
    ]
    result = subprocess.run(cmd, cwd=repo, env=_git_env(commit), capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed:\n{result.stdout}{result.stderr}")
    return result.stdout


def _steps(history: Path) -> list[Path]:
    steps = sorted(p for p in (history / "steps").iterdir() if p.is_dir())
    if not steps:
        raise FileNotFoundError(f"no history steps in {history / 'steps'}")
    return steps


def _apply_overlay(step: Path, dest: Path) -> None:
    delete = step / "delete.txt"
    if delete.exists():
        for line in delete.read_text(encoding="utf-8").splitlines():
            rel = line.strip()
            if rel and not rel.startswith("#"):
                target = dest / rel
                if target.is_dir():
                    shutil.rmtree(target)
                elif target.exists():
                    target.unlink()
    files = step / "files"
    if not files.is_dir():
        return
    for src in sorted(files.rglob("*")):
        if src.is_dir() or "__pycache__" in src.parts or src.suffix == ".pyc":
            continue
        target = dest / src.relative_to(files)
        target.parent.mkdir(parents=True, exist_ok=True)
        # Normalise line endings (a Windows checkout may have CRLF) and drop file modes.
        data = src.read_bytes().replace(b"\r\n", b"\n")
        if target.exists():
            target.unlink()
        target.write_bytes(data)


def build_sample_repo(dest: str | os.PathLike, *, overwrite: bool = False) -> Path:
    """Replay examples/shop_history into a fresh git repo at `dest` and return its path.

    Raises FileExistsError if `dest` exists and is not empty, unless `overwrite=True`
    (then it is deleted first).
    """
    dest = Path(dest)
    if dest.exists():
        if dest.is_file() or any(dest.iterdir()):
            if not overwrite:
                raise FileExistsError(f"{dest} exists and is not empty (use overwrite=True)")
            if dest.is_dir():
                shutil.rmtree(dest)
            else:
                dest.unlink()
    dest.mkdir(parents=True, exist_ok=True)

    _git(dest, "init", "-q")
    _git(dest, "symbolic-ref", "HEAD", "refs/heads/main")
    for step in _steps(HISTORY_DIR):
        commit = json.loads((step / "commit.json").read_text(encoding="utf-8"))
        _apply_overlay(step, dest)
        _git(dest, "add", "-A")
        _git(dest, "commit", "-q", "--no-verify", "--allow-empty", "-m", commit["message"], commit=commit)
    return dest


def head_sha(repo: str | os.PathLike) -> str:
    """The HEAD commit SHA of a repo built by `build_sample_repo`."""
    return _git(Path(repo), "rev-parse", "HEAD").strip()
