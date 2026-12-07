"""Hashes and versions that go with every output."""

from __future__ import annotations

import hashlib

from perunit_study import config as config_module
from perunit_study import provenance


def test_sha256_and_relative_keys(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "x.csv").write_bytes(b"1,2\n")
    (tmp_path / "y.json").write_bytes(b"{}")
    found = provenance.hash_files(tmp_path, [tmp_path / "y.json", tmp_path / "a" / "x.csv"])
    assert found == {"a/x.csv": hashlib.sha256(b"1,2\n").hexdigest(), "y.json": hashlib.sha256(b"{}").hexdigest()}


def test_manifest_carries_inputs_config_and_versions_and_no_clock(cfg):
    snap = config_module.snapshot(cfg)
    a = provenance.manifest(inputs={"cases": {"files": {"f": "00"}}}, config_snapshot=snap)
    b = provenance.manifest(inputs={"cases": {"files": {"f": "00"}}}, config_snapshot=snap)
    assert a == b
    assert a["config"]["sha256"] == snap["sha256"] and a["inputs"]["cases"]["files"] == {"f": "00"}
    assert a["versions"]["perunit"] != "not installed" and "python" in a["versions"]


def test_git_commit_outside_a_checkout_is_none(tmp_path):
    assert provenance.git_commit(tmp_path / "nowhere") is None
