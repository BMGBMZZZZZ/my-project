"""Cross-check: the matrices of E3 solved by pandapower instead of perunit, on the same networks."""

from __future__ import annotations

import csv
import json
import os

import pytest

from perunit_study import config as config_module
from perunit_study import crosscheck
from perunit_study.kernel import BACKEND_VARIABLE, Kernel

from test_e3 import small_e3  # noqa: F401


def table(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return path


def test_two_tables_are_held_against_each_other_column_by_column(tmp_path):
    ours = table(tmp_path / "a.csv", [
        {"scenario": "s1", "mode": "m1", "passed": "1", "vm": "1.000000", "taps": "", "x_detail": "1.00 kA"},
        {"scenario": "s2", "mode": "m1", "passed": "1", "vm": "0.990000", "taps": "T=-1", "x_detail": "2.00 kA"},
        {"scenario": "s3", "mode": "m1", "passed": "0", "vm": "", "taps": "", "x_detail": ""},
    ])
    theirs = table(tmp_path / "b.csv", [
        {"scenario": "s1", "mode": "m1", "passed": "1", "vm": "1.000001", "taps": "", "x_detail": "1.00 kA"},  # the last digit written: the same
        {"scenario": "s2", "mode": "m1", "passed": "0", "vm": "0.980000", "taps": "", "x_detail": "2.10 kA"},
        {"scenario": "s3", "mode": "m1", "passed": "0", "vm": "", "taps": "", "x_detail": ""},
    ])
    found, listed = crosscheck.compare_tables(ours, theirs, ("scenario", "mode"), state=("passed", "taps"))
    assert found["rows"] == 3 and found["rows_differing"] == 1
    assert found["rows_differing_in_state"] == {"passed": 1, "taps": 1}
    assert found["columns_differing"]["vm"]["largest_abs_difference"] == pytest.approx(0.01) and found["columns_differing"]["vm"]["at"] == "s2 m1"
    assert found["columns_differing"]["x_detail"]["rows"] == 1  # counted
    assert {r["column"] for r in listed} == {"passed", "vm", "taps"}  # and not listed: its numbers have their own columns
    table(tmp_path / "c.csv", [{"scenario": "s1", "mode": "m1", "passed": "1", "vm": "1", "taps": "", "x_detail": ""}])
    with pytest.raises(RuntimeError, match="same rows"):
        crosscheck.compare_tables(ours, tmp_path / "c.csv", ("scenario", "mode"))


def test_the_solver_is_named_and_perunit_unless_asked(cases_root, monkeypatch):
    monkeypatch.delenv(BACKEND_VARIABLE, raising=False)
    assert Kernel.from_cases(cases_root).backend == "perunit"
    monkeypatch.setenv(BACKEND_VARIABLE, "pandapower")
    assert Kernel.from_cases(cases_root).backend == "pandapower"  # what the worker processes of a run read
    assert Kernel.from_cases(cases_root, backend="perunit").backend == "perunit"
    with pytest.raises(ValueError, match="unknown backend"):
        Kernel.from_cases(cases_root, backend="other")
    with pytest.raises(ValueError, match="another solver"):
        crosscheck.run(".", cases_root, ".", ".", config=config_module.load(), backend="perunit")


def test_pandapower_gives_the_matrix_of_e3_on_the_small_case(small_e3, cases_root, sections_root, tmp_path):  # noqa: F811
    """One section, T1: the verdict and the binding criterion of every cell are those perunit gives.

    Two numbers differ. The highest currents, by up to some ampere:
    pandapower adds what the converters feed as phasors, perunit by
    magnitude (docs/reports/M2S.md, difference 13; the size is worked out
    in test_e3.py). And the peak current: at a bus that a generator shares
    with another source (here a motor, through closed switches),
    pandapower's method C keeps the generator alone at the equivalent
    frequency and perunit keeps both (difference 2; worked by hand in
    python/tests/test_iec60909_by_hand.py).
    """
    e3_out, _ = small_e3
    summary = crosscheck.run(e3_out, cases_root, sections_root, tmp_path, config=config_module.load(), topologies=("T1",), sections=("S001",))
    assert BACKEND_VARIABLE not in os.environ  # put back
    assert summary["backend"] == "pandapower" and summary["cells"] > 0
    assert summary["cells_with_another_verdict"] == 0 and summary["cells_with_another_binding_criterion"] == 0
    found = summary["topologies"]["T1"]["cells"]["columns_differing"]
    for name in ("vm_min_pu", "vm_max_pu", "loss_mw", "trafo_loading_max_percent"):
        assert name not in found  # the power flow: the same to the digits written
    assert 0 < found["ik_max_ka"]["largest_abs_difference"] < 2e-3
    assert float(found["ik_max_ka"]["perunit"]) > float(found["ik_max_ka"]["other"])
    assert json.loads((tmp_path / "summary.json").read_text(encoding="utf-8")) == summary
    assert set(summary["inputs"]) == {"e3", "cases", "sections"}
    with open(tmp_path / "differences.csv", encoding="utf-8", newline="") as stream:
        assert next(csv.reader(stream)) == ["topology", "table", "scenario", "mode", "column", "perunit", "other", "abs_difference"]
