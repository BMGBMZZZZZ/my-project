"""What the installed wheel has to contain."""

from __future__ import annotations

from importlib import metadata
from pathlib import Path

import perunit

ROOT = Path(__file__).resolve().parents[2]


def test_wheel_carries_both_licence_texts():
    files = [str(f) for f in metadata.distribution("perunit").files or []]
    for name in ("LICENSE-MIT", "LICENSE-APACHE"):
        assert any(f.endswith(name) for f in files), f"{name} is missing from the wheel: {files}"


def test_licence_copies_match_the_repository_root():
    for name in ("LICENSE-MIT", "LICENSE-APACHE"):
        assert (ROOT / "python" / name).read_bytes() == (ROOT / name).read_bytes(), name


def test_package_is_typed_and_versioned():
    files = [str(f) for f in metadata.distribution("perunit").files or []]
    assert any(f.endswith("py.typed") for f in files)
    assert metadata.version("perunit") == perunit.__version__
