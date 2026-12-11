"""Cheap workspace snapshots for showing what a Pipeline step changed."""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
from typing import Any

MAX_FILES = 20000
MAX_DIFF_ITEMS = 200
IGNORED_DIRS = frozenset({
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "dist",
    "build",
    ".tb",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
})
IGNORED_SUFFIXES = (".pyc", ".pyo")


def snapshot(workspace: Any) -> dict[str, list[int]]:
    """Return ``{relative_path: [size, mtime_ns]}`` for regular files.

    Directories used by tooling are skipped at any depth. A workspace with more
    than ``MAX_FILES`` regular files has no useful baseline, so it yields ``{}``.
    Symlinks are not ordinary files and are not traversed.
    """
    try:
        root = Path(os.fspath(workspace)).expanduser()
    except (TypeError, ValueError, OSError):
        return {}
    try:
        if not root.is_dir():
            return {}
        root = root.resolve()
    except OSError:
        return {}

    result: dict[str, list[int]] = {}
    pending: list[tuple[Path, PurePosixPath]] = [(root, PurePosixPath())]
    while pending:
        directory, relative_dir = pending.pop()
        try:
            scanner = os.scandir(directory)
        except OSError:
            continue
        with scanner:
            for entry in scanner:
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    is_dir = False
                if is_dir:
                    if entry.name in IGNORED_DIRS:
                        continue
                    pending.append((Path(entry.path), relative_dir / entry.name))
                    continue
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    if entry.name.endswith(IGNORED_SUFFIXES):
                        continue
                    stat = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if len(result) >= MAX_FILES:
                    return {}
                path = str(relative_dir / entry.name)
                result[path] = [stat.st_size, stat.st_mtime_ns]
    return result


def diff(before: Any, after: Any) -> dict[str, Any]:
    """Compare two snapshots without reading any file content.

    Lists are sorted and capped at ``MAX_DIFF_ITEMS``; counts always report the
    full number of paths in each category.
    """
    before = before if isinstance(before, dict) else {}
    after = after if isinstance(after, dict) else {}
    before_paths = set(before)
    after_paths = set(after)
    added = sorted(after_paths - before_paths)
    deleted = sorted(before_paths - after_paths)
    modified = sorted(
        path
        for path in before_paths & after_paths
        if before[path] != after[path]
    )
    return {
        "added": added[:MAX_DIFF_ITEMS],
        "modified": modified[:MAX_DIFF_ITEMS],
        "deleted": deleted[:MAX_DIFF_ITEMS],
        "counts": {
            "added": len(added),
            "modified": len(modified),
            "deleted": len(deleted),
        },
    }
