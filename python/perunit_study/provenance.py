"""Hashes and versions stored with every output, so that it can be reproduced."""

from __future__ import annotations

import hashlib
import os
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


FRAMEWORK = Path("docs/study/FRAMEWORK.md")
CRITERIA = Path("python/perunit_study/config/criteria.json")
PACKAGED_CRITERIA = Path(__file__).resolve().parent / "config" / "criteria.json"


def _git(root: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.rstrip("\n") or None


def repository() -> Path | None:
    """The checkout of this repository a run belongs to, or ``None``.

    ``PERUNIT_STUDY_REPOSITORY`` if it is set; else the checkout this
    package is imported from (an editable install); else the checkout the
    working directory is in (the package installed as a wheel and run from
    the repository, as in CI). A directory counts only if it holds the
    framework text.
    """
    here = Path(__file__).resolve().parents[2]
    for candidate in (os.environ.get("PERUNIT_STUDY_REPOSITORY"), here, _git(Path.cwd(), "rev-parse", "--show-toplevel")):
        if candidate and (Path(candidate) / FRAMEWORK).is_file():
            return Path(candidate).resolve()
    return None


def basis(root: str | Path | None = None) -> dict[str, Any]:
    """The documents a result rests on: the framework text and the criteria file, each with its version and commit.

    The criteria file is the packaged one, which is the one a run reads;
    its ``commit`` is the last commit that changed it in the repository,
    given only if the file there has the same bytes. The framework text is
    read from the repository (``root``, else :func:`repository`).
    ``repository_commit`` is the commit of that checkout and ``modified``
    the files of the study layer that differ from it (none for a result
    made from a commit). Without a repository the commits and the version
    of the framework text are ``None``.
    """
    root = repository() if root is None else Path(root)
    text = PACKAGED_CRITERIA.read_text(encoding="utf-8")
    match = re.search(r'"version": "([^"]+)"', text)
    criteria: dict[str, Any] = {"path": CRITERIA.as_posix(), "version": match.group(1) if match else None, "sha256": sha256(PACKAGED_CRITERIA), "commit": None}
    framework: dict[str, Any] = {"path": FRAMEWORK.as_posix(), "version": None, "sha256": None, "commit": None}
    found: dict[str, Any] = {"repository_commit": None, "modified": [], "framework": framework, "criteria": criteria}
    if root is None:
        return found
    found["repository_commit"] = _git(root, "rev-parse", "HEAD")
    changed = _git(root, "status", "--porcelain", "--", "python/perunit_study", str(FRAMEWORK))
    found["modified"] = sorted(line.split(maxsplit=1)[1] for line in changed.splitlines()) if changed else []
    if (root / FRAMEWORK).is_file():
        match = re.search(r"版本 (v[0-9.]+)", (root / FRAMEWORK).read_text(encoding="utf-8"))
        framework.update({"version": match.group(1) if match else None, "sha256": sha256(root / FRAMEWORK), "commit": _git(root, "log", "-1", "--format=%H", "--", str(FRAMEWORK))})
    if (root / CRITERIA).is_file() and sha256(root / CRITERIA) == criteria["sha256"]:
        criteria["commit"] = _git(root, "log", "-1", "--format=%H", "--", str(CRITERIA))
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
