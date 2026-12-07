"""E1: the 54 published TR4 sections, perunit against pandapower 3.5.6."""

from __future__ import annotations

from perunit_study import config as config_module
from perunit_study import e1


def test_perunit_reproduces_the_published_sections_on_every_network(unpacked_cases_root, cfg):
    report = e1.recompute(unpacked_cases_root, cfg)
    assert report["refused"] == [], "perunit refused elements: " + "; ".join(sorted({r["message"] for r in report["refused"]}))
    assert report["not_converged"] == []
    assert report["sections"] == 54 and set(report["networks"]) == {"mother", "T1", "T2", "T3", "T4"}
    for name, n in report["networks"].items():
        assert n["sections_compared"] == 54, name
        assert n["max_abs_dvm_pu"] <= cfg["e1"]["vm_tol_pu"], (name, n["max_abs_dvm_at"])
        assert n["max_abs_dva_degree"] <= cfg["e1"]["va_tol_degree"], (name, n["max_abs_dva_at"])
        assert n["max_abs_dvm_pu_vs_published"] <= cfg["e1"]["published_vm_tol_pu"], name
        assert n["published_bus_values_compared"] > 0
    assert report["passed"]


def test_manifest_hashes_the_inputs(unpacked_cases_root, cfg):
    m = e1.manifest(unpacked_cases_root, config_module.snapshot(cfg))
    files = m["inputs"]["cases"]["files"]
    assert "projects/tr4/solvers/tr4-phase2/build_pandapower.py" in files and "projects/tr4/topology-study/topologies/T4/network.json" in files
    assert all(len(h) == 64 for h in files.values()) and m["config"]["sha256"]
