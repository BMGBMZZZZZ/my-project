"""Hashes and versions stored with every output, so that it can be reproduced."""

from __future__ import annotations

import hashlib
import platform
import re
import subprocess
from importlib import metadata
from pathlib import Path
from typing import Any, Iterable, Mapping


def sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def hash_files(root: str | Path, paths: Iterable[str | Path]) -> dict[str, str]:
    """SHA-256 of each file, keyed by its path relative to ``root``."""
    root = Path(root)
    return {Path(p).resolve().relative_to(root.resolve()).as_posix(): sha256(p) for p in sorted(map(Path, paths))}


def git_commit(directory: str | Path) -> str | None:
    """The commit a checkout is at, or ``None`` if it is not one."""
    try:
        out = subprocess.run(
            ["git", "-C", str(directory), "rev-parse", "HEAD"], capture_output=True, text=True, check=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


REPOSITORY = Path(__file__).resolve().parents[2]
FRAMEWORK = Path("docs/study/FRAMEWORK.md")
CRITERIA = Path("python/perunit_study/config/criteria.json")


def _git(root: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def basis(root: str | Path = REPOSITORY) -> dict[str, Any]:
    """The documents a result rests on: the framework text and the criteria file, each with its version and commit.

    ``commit`` is the last commit that changed the file, ``repository_commit``
    the commit of the checkout the code ran from, and ``modified`` the files
    of the study layer that differ from it (none for a result made from a
    commit). Outside a checkout the commits are ``None``.
    """
    root = Path(root)
    found: dict[str, Any] = {"repository_commit": _git(root, "rev-parse", "HEAD")}
    changed = _git(root, "status", "--porcelain", "--", "python/perunit_study", str(FRAMEWORK))
    found["modified"] = sorted(line.split(maxsplit=1)[1] for line in changed.splitlines()) if changed else []
    for name, path in (("framework", FRAMEWORK), ("criteria", CRITERIA)):
        entry: dict[str, Any] = {"path": path.as_posix(), "version": None, "sha256": None, "commit": None}
        if (root / path).is_file():
            text = (root / path).read_text(encoding="utf-8")
            match = re.search(r"版本 (v[0-9.]+)" if name == "framework" else r'"version": "([^"]+)"', text)
            entry.update({"version": match.group(1) if match else None, "sha256": sha256(root / path), "commit": _git(root, "log", "-1", "--format=%H", "--", str(path))})
        found[name] = entry
    return found


def versions(packages: Iterable[str] = ("perunit", "pandapower", "numpy", "pandas")) -> dict[str, str]:
    found = {"python": platform.python_version()}
    for name in packages:
        try:
            found[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            found[name] = "not installed"
    return found


def manifest(*, inputs: Mapping[str, Any], config_snapshot: Mapping[str, Any], extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """What a result file carries: input hashes, the configuration, versions.

    No timestamp: the same inputs and configuration give the same bytes.
    """
    return {"inputs": dict(inputs), "config": dict(config_snapshot), "versions": versions(), **dict(extra or {})}
