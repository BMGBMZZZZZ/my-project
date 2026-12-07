"""Hashes and versions stored with every output, so that it can be reproduced."""

from __future__ import annotations

import hashlib
import platform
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
