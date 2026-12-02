"""Opening the persistent Relate store."""

from __future__ import annotations

import os
from pathlib import Path

import relate

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STORE = REPO_ROOT / "store" / "ripple.rl"


def store_path(path: str | os.PathLike | None = None) -> Path:
    """Resolve the store path: explicit arg, then $RIPPLE_STORE, then the default."""
    if path is not None:
        return Path(path)
    env = os.environ.get("RIPPLE_STORE")
    return Path(env) if env else DEFAULT_STORE


def connect(path: str | os.PathLike | None = None, read_only: bool = False) -> relate.Connection:
    """Open (or create) the Relate store. A `.rl` path is a single-file store."""
    p = store_path(path)
    if not read_only:
        p.parent.mkdir(parents=True, exist_ok=True)
    return relate.connect(str(p), read_only=read_only)
