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


def test_the_basis_names_the_framework_text_and_the_criteria_file(tmp_path, monkeypatch):
    """Version, hash and last commit of both. The criteria file is the packaged one; the framework text needs the repository."""
    found = provenance.basis()
    assert found["criteria"]["path"] == "python/perunit_study/config/criteria.json" and found["criteria"]["version"] == config_module.load()["version"] == "1.6-E6"
    assert found["criteria"]["sha256"] == provenance.sha256(config_module.DEFAULT_PATH)
    assert found["framework"]["path"] == "docs/study/FRAMEWORK.md" and isinstance(found["modified"], list)
    root = provenance.repository()
    if root is not None:  # the tests run from a checkout: the framework text is found, whether the package is a wheel or not
        assert found["framework"]["version"] == "v1.6" and found["framework"]["sha256"] == provenance.sha256(root / provenance.FRAMEWORK)
        assert found["repository_commit"] and found["framework"]["commit"]
    # a made-up checkout that is not a git repository: the framework text is read, the commits are not known
    (tmp_path / "docs" / "study").mkdir(parents=True)
    (tmp_path / "docs" / "study" / "FRAMEWORK.md").write_text("# title\n\n> 版本 v9.9（2027-01-01），定稿。\n", encoding="utf-8")
    alone = provenance.basis(tmp_path)
    assert alone["framework"]["version"] == "v9.9" and alone["framework"]["commit"] is None and len(alone["framework"]["sha256"]) == 64
    assert alone["criteria"] == {**found["criteria"], "commit": None}  # no criteria file there to hold the packaged one against
    monkeypatch.setenv("PERUNIT_STUDY_REPOSITORY", str(tmp_path))
    assert provenance.repository() == tmp_path.resolve() and provenance.basis()["framework"]["version"] == "v9.9"
    # nowhere to look: the criteria file is still named
    monkeypatch.delenv("PERUNIT_STUDY_REPOSITORY")
    monkeypatch.setattr(provenance, "repository", lambda: None)
    nowhere = provenance.basis()
    assert nowhere["framework"]["version"] is None and nowhere["repository_commit"] is None and nowhere["criteria"]["version"] == "1.6-E6"
