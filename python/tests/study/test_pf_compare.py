"""Part 6: side-by-side tables of PowerFactory exports and engine results, on fake exports (no PowerFactory run)."""

from __future__ import annotations

import csv
import json

import pytest

import pf_fixtures as fx
from perunit_study.pf import compare


def _read(path):
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


@pytest.fixture()
def full(tmp_path):
    exports = fx.fake_exports(tmp_path / "exports")
    summary = compare.run(fx.HANDOVER, fx.RESULTS, exports, tmp_path / "out", fx.INTERFACE)
    return summary, tmp_path / "out"


def test_every_table_is_written_and_paired(full):
    summary, out = full
    assert set(summary["tables"]) == {"pkg0_bus", "pkg0_branch", "pkg0_source", "pkg0_summary", "pkg2_cells", "pkg4_sc_max", "pkg4_sc_min", "pkg7_motor"}
    for name, item in summary["tables"].items():
        assert (out / f"{name}.csv").is_file()
        assert item["status"] == "side_by_side", name
        assert item["both"] > 0, name
    assert "未在 PowerFactory 中运行过" in (out / "COMPARE.md").read_text(encoding="utf-8")
    assert json.loads((out / "compare.json").read_text(encoding="utf-8"))["tables"] == summary["tables"]


def test_reference_rows_all_paired_and_difference_is_the_offset(full):
    summary, out = full
    for name in ("pkg0_bus", "pkg0_branch", "pkg0_source", "pkg0_summary", "pkg2_cells", "pkg7_motor"):
        assert summary["tables"][name]["engine_only"] == 0 and summary["tables"][name]["pf_only"] == 0, name
    bus = _read(out / "pkg0_bus.csv")
    assert len(bus) == len(fx.rows(fx.texts()["reference/bus.csv"]))
    for r in bus:
        if r["engine_vm_pu"] != "NA":
            assert float(r["diff_vm_pu"]) == pytest.approx(fx.OFFSET, abs=1e-9)
    for r in _read(out / "pkg4_sc_max.csv"):
        if r["in_pf"] == "1":
            assert float(r["diff_ik_ka"]) == pytest.approx(fx.OFFSET, abs=1e-9)


def test_no_tolerance_no_verdict(full):
    """The tables carry values and arithmetic differences only."""
    _, out = full
    for path in out.glob("*.csv"):
        header = next(csv.reader(path.open(encoding="utf-8")))
        for col in header:
            assert not any(w in col for w in ("tol", "ok", "match", "pass_pf", "verdict_pf", "agree")), (path.name, col)
    md = (out / "COMPARE.md").read_text(encoding="utf-8")
    assert "不设容差、不下结论" in md


def test_pkg2_cells_join_every_availability_and_aggregate(full):
    summary, out = full
    t = fx.texts()
    rows = _read(out / "pkg2_cells.csv")
    adopted = fx.rows(t["reference/adopted_margins.csv"])
    assert summary["tables"]["pkg2_cells"]["engine_only"] == 0
    assert sum(r["in_engine"] == "1" for r in rows) == len(adopted)
    first = next(r for r in rows if r["pf_violations"] not in ("0", "NA"))
    assert first["pf_violation_list"].startswith("BUS_LOAD_10_I:vm_pu=")
    agg = [r for r in rows if r["pf_vm_min_station_pu"] not in ("NA",)]
    assert agg and all(float(r["pf_vm_min_station_pu"]) == 0.95 and r["pf_trafo_max"] == "TR_MAIN_I" for r in agg)


def test_pkg4_other_fault_types_are_not_paired(full):
    _, out = full
    rows = _read(out / "pkg4_sc_max.csv")
    assert all("spgf" not in v for r in rows for v in r.values())


def test_missing_export_is_reported_not_invented(tmp_path):
    exports = fx.fake_exports(tmp_path / "exports", skip=("pkg7_motor.csv", "pkg4_envelope.csv"), drop_first=("pkg0_bus.csv",))
    summary = compare.run(fx.HANDOVER, fx.RESULTS, exports, tmp_path / "out", fx.INTERFACE)
    assert summary["tables"]["pkg7_motor"]["status"] == "no_export"
    assert summary["tables"]["pkg4_sc_max"]["status"] == "no_export"
    assert summary["tables"]["pkg0_bus"]["engine_only"] == 1
    for r in _read(tmp_path / "out" / "pkg7_motor.csv"):
        assert r["pf_vm_during_pu"] == "NA" and r["diff_vm_during_pu"] == "NA"


def test_pf_only_rows_are_kept(tmp_path):
    exports = fx.fake_exports(tmp_path / "exports")
    with (exports / "pkg0_bus.csv").open("a", encoding="utf-8") as f:
        f.write("NOT_A_CELL,BUS_X,1,0,35\n")
    summary = compare.run(fx.HANDOVER, fx.RESULTS, exports, tmp_path / "out", fx.INTERFACE)
    assert summary["tables"]["pkg0_bus"]["pf_only"] == 1


def test_wrong_header_stops_with_the_list(tmp_path):
    exports = fx.fake_exports(tmp_path / "exports")
    (exports / "pkg0_source.csv").write_text("cell_id,source,p_mw,q_mvar\n", encoding="utf-8")
    with pytest.raises(compare.ExportError, match="pkg0_source.csv"):
        compare.run(fx.HANDOVER, fx.RESULTS, exports, tmp_path / "out", fx.INTERFACE)


def test_duplicate_keys_are_counted(tmp_path):
    exports = fx.fake_exports(tmp_path / "exports")
    lines = (exports / "pkg0_summary.csv").read_text(encoding="utf-8").splitlines()
    (exports / "pkg0_summary.csv").write_text("\n".join(lines + [lines[1]]) + "\n", encoding="utf-8")
    summary = compare.run(fx.HANDOVER, fx.RESULTS, exports, tmp_path / "out", fx.INTERFACE)
    assert summary["tables"]["pkg0_summary"]["pf_duplicate_keys"] == 1


def test_cli(tmp_path):
    import argparse

    from perunit_study.pf import cli

    exports = fx.fake_exports(tmp_path / "exports")
    args = argparse.Namespace(stage="pf-compare", handover=fx.HANDOVER, results=fx.RESULTS, exports=exports, out=tmp_path / "out",
                              interface=fx.INTERFACE)
    assert cli.run(args, {}) == 0
    assert (tmp_path / "out" / "COMPARE.md").is_file()
