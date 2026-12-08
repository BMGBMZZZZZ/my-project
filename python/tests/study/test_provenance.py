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


def test_the_basis_names_the_framework_text_and_the_criteria_file(tmp_path):
    """Version, hash and last commit of both; outside a checkout the commits are not known and the rest still is."""
    found = provenance.basis()
    assert found["framework"]["path"] == "docs/study/FRAMEWORK.md" and found["framework"]["version"] == "v1.6"
    assert found["criteria"]["path"] == "python/perunit_study/config/criteria.json" and found["criteria"]["version"] == "1.6-E6"
    assert found["criteria"]["sha256"] == provenance.sha256(provenance.REPOSITORY / provenance.CRITERIA)
    assert isinstance(found["modified"], list)
    (tmp_path / "docs" / "study").mkdir(parents=True)
    (tmp_path / "docs" / "study" / "FRAMEWORK.md").write_text("# title\n\n> 版本 v9.9（2027-01-01），定稿。\n", encoding="utf-8")
    alone = provenance.basis(tmp_path)
    assert alone["framework"]["version"] == "v9.9" and alone["framework"]["commit"] is None and len(alone["framework"]["sha256"]) == 64
    assert alone["criteria"] == {"path": "python/perunit_study/config/criteria.json", "version": None, "sha256": None, "commit": None}
