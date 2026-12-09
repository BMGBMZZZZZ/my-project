"""Part 4: the five self-checks pass on the written package and fail on a corrupted one."""

from __future__ import annotations

import csv
import io

import pytest

import pf_fixtures as fx
from perunit_study.pf import selfcheck


@pytest.fixture(scope="module")
def texts():
    return fx.texts()


def _edit(texts, path, row_match, column, new):
    """A copy of the package with one cell changed (manifest left as it was)."""
    rows = fx.rows(texts[path])
    header = next(csv.reader(io.StringIO(texts[path])))
    hit = 0
    for r in rows:
        if row_match(r):
            r[column] = new(r[column])
            hit += 1
    assert hit, (path, column)
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=header, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return {**texts, path: out.getvalue()}


def test_written_package_passes_the_checks_without_inputs(texts):
    for check in (selfcheck.check_readback, selfcheck.check_physics, selfcheck.check_rules, selfcheck.check_consistency):
        c = check(texts)
        assert c.passed, (c.name, c.findings[:5])


def test_report_written_with_the_package_says_passed():
    md = (fx.HANDOVER / "SELFCHECK.md").read_text(encoding="utf-8")
    assert md.count("| 通过 |") == 5 and "不通过" not in md
    assert "未在 PowerFactory 中运行过" in md


def test_consistency_fails_on_an_edited_file(texts):
    bad = _edit(texts, "build/bus.csv", lambda r: r["bus_id"] == "BUS_LOAD_10_I", "vn_kv", lambda v: "11")
    c = selfcheck.check_consistency(bad)
    assert not c.passed and any("SHA-256" in f for f in c.findings)


def test_consistency_fails_on_an_unknown_element(texts):
    bad = _edit(texts, "contingencies.csv", lambda r: r["event_id"] == "OUT_TR_MAIN_I", "elements", lambda v: "TR_NOWHERE")
    c = selfcheck.check_consistency(bad)
    assert any("TR_NOWHERE" in f for f in c.findings)


def test_physics_fails_when_an_island_does_not_balance(texts):
    cell = next(r["cell_id"] for r in fx.rows(texts["reference/cells.csv"]) if r["mode"] == "T4-M21")
    bad = _edit(texts, "reference/source.csv", lambda r: r["cell_id"] == cell and r["source_id"] == "BESS_A", "p_mw", lambda v: str(float(v) + 1.0))
    assert not selfcheck.check_physics(bad).passed


def test_rules_fail_on_a_switch_against_the_mode_table(texts):
    cell = next(r["cell_id"] for r in fx.rows(texts["reference/cells.csv"]) if r["mode"] == "T4-M19" and r["event"] == "NONE")
    bad = _edit(texts, "reference/state.csv", lambda r: r["cell_id"] == cell, "SW_TIE_LOAD_10", lambda v: "0" if v == "1" else "1")
    c = selfcheck.check_rules(bad)
    assert not c.passed and any("SW_TIE_LOAD_10" in f for f in c.findings)


def test_readback_fails_when_the_reference_voltage_is_wrong(texts):
    cell = next(r["cell_id"] for r in fx.rows(texts["reference/cells.csv"]) if r["mode"] == "T4-M19")
    bad = _edit(texts, "reference/bus.csv", lambda r: r["cell_id"] == cell and r["bus_id"] == "BUS_LOAD_10_I", "vm_pu", lambda v: str(float(v) + 0.01))
    assert not selfcheck.check_readback(bad).passed


# ---------------------------------------------------------------- with the TR4 inputs

@pytest.fixture(scope="module")
def inp(cases_root, sections_root):
    from perunit_study import config as config_module
    from perunit_study.pf import common

    return common.load(cases_root, sections_root, fx.RESULTS, config_module.load())


def test_resolve_passes_on_the_written_package(texts, inp):
    c = selfcheck.check_resolve(texts, inp)
    assert c.passed, c.findings[:5]
    assert c.stats["adopted_cells"] == 1848


def test_resolve_fails_when_a_stored_margin_differs(texts, inp):
    cid = fx.rows(texts["reference/adopted_margins.csv"])[0]["cell_id"]
    bad = _edit(texts, "reference/adopted_margins.csv", lambda r: r["cell_id"] == cid, "stored_text", lambda v: "P|0.999999")
    assert not selfcheck.check_resolve(bad, inp).passed


def test_failed_check_writes_nothing(tmp_path, inp, monkeypatch, cases_root, sections_root):
    import argparse

    from perunit_study.pf import cli, handover

    monkeypatch.setattr(handover, "generate", lambda *a, **k: (fx.texts(), {}))
    failing = selfcheck.Check("rules", "x")
    failing.findings.append("forced")
    monkeypatch.setattr(selfcheck, "run", lambda texts, inp=None, **k: [failing])
    out = tmp_path / "pkg"
    args = argparse.Namespace(stage="pf-handover", cases=cases_root, sections=sections_root, results=fx.RESULTS, out=out, processes=1)
    from perunit_study import config as config_module

    assert cli.run(args, config_module.load()) == 1
    assert not out.exists()
