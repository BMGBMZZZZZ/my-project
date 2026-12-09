"""E5: one assumption at a time, the cover and the ranking against the E3 run (framework 9.4 and 11)."""

from __future__ import annotations

import copy
import csv
import json

import pytest

import mini
from perunit_study import config as config_module
from perunit_study import e3, inputs, provenance, sensitivity
from perunit_study.model import NetworkModel

from test_e3 import SMALL, small_e3  # noqa: F401  (the E3 run every case starts from)


def test_the_cases_are_those_agreed_and_each_names_its_assumption(cfg_controls):
    cases = sensitivity.cases(cfg_controls)
    assert list(cases) == ["grid_short_circuit_power", "rated_short_circuit_current", "tap_range", "motor_start_power_factor", "bess_current_multiple",
                           "pv_current_multiple", "pcc_power_factor", "voltage_35kv_normal",
                           "oltc_target", "oltc_deadband", "peak_withstand_current", "capacitor_step_limit", "droop"]
    values = {name: {label: v.get("set", v.get("input_overrides")) for label, v in spec["variants"].items()} for name, spec in cases.items()}
    assert values["grid_short_circuit_power"] == {"only_711.2_mva": {"grid_short_circuit_power_mva": 711.2}, "only_1016_mva": {"grid_short_circuit_power_mva": 1016.0}}
    assert [list(v.values())[0] for v in values["rated_short_circuit_current"].values()] == [{"35": 25.0, "10": 25.0}, {"35": 40.0, "10": 40.0}]
    assert [list(v.values())[0] for v in values["tap_range"].values()] == [2, 4]
    assert [list(v.values())[0] for v in values["motor_start_power_factor"].values()] == [0.15, 0.3]
    assert [v["converter_current_multiple_pu"] for v in values["bess_current_multiple"].values()] == [{"bess": 1.2}, {"bess": 2.0}]
    assert [v["converter_current_multiple_pu"] for v in values["pv_current_multiple"].values()] == [{"pv": 1.1}, {"pv": 1.5}]
    assert [list(v.values())[0] for v in values["pcc_power_factor"].values()] == [0.9, 0.98]
    # 2026-12-09: assumptions 11, 17 and 20
    assert values["oltc_target"] == {"1.02_pu": {"tap_control.target_vm_pu": 1.02}}
    assert [list(v.values())[0] for v in values["oltc_deadband"].values()] == [0.01, 0.02]
    assert [list(v.values())[0] for v in values["peak_withstand_current"].values()] == [{"35": 63.0, "10": 63.0}, {"35": 100.0, "10": 100.0}]
    assert [list(v.values())[0] for v in values["capacitor_step_limit"].values()] == [0.03, 0.025]
    assert (cases["oltc_target"]["method"], cases["peak_withstand_current"]["method"], cases["capacitor_step_limit"]["method"]) == ("recompute", "rejudge", "rejudge")
    assert list(cases["droop"]["variants"]) == ["2_percent", "5_percent"]
    assert all(spec["assumption"] and spec["method"] in {"rejudge", "rescan", "recompute", "motor", "droop"} for spec in cases.values())
    # every variant gives a configuration that passes the check, and the packaged one is not touched
    before = copy.deepcopy(cfg_controls)
    for spec in cases.values():
        for variant in spec["variants"].values():
            sensitivity.variant_config(cfg_controls, variant)
    assert cfg_controls == before


def test_a_variant_sets_one_value_and_nothing_else(cfg_controls):
    changed = sensitivity.variant_config(cfg_controls, {"set": {"tap_control.steps_each_side": 2}})
    assert changed["tap_control"]["steps_each_side"] == 2 and cfg_controls["tap_control"]["steps_each_side"] == 3
    changed["tap_control"]["steps_each_side"] = 3
    assert changed == cfg_controls
    with pytest.raises(config_module.ConfigError, match="no key"):  # a key that is not there is not made
        sensitivity.variant_config(cfg_controls, {"set": {"tap_control.steps": 2}})
    other = sensitivity.variant_config(cfg_controls, {"input_overrides": {"grid_short_circuit_power_mva": 711.2}})
    assert other.pop("input_overrides") == {"grid_short_circuit_power_mva": 711.2} and other == cfg_controls


def test_the_network_file_is_read_with_the_values_of_a_variant(tmp_path, cfg_controls):
    path = tmp_path / "network.json"
    path.write_text(json.dumps(mini.mini_model()), encoding="utf-8")
    plain = inputs.read_network(path, cfg_controls)
    assert plain == inputs.read_json(path)
    one = inputs.read_network(path, {**cfg_controls, "input_overrides": {"grid_short_circuit_power_mva": 711.2}})
    assert [(g["s_sc_min_mva"], g["s_sc_max_mva"]) for g in one["external_grids"]] == [(711.2, 711.2)] * 2
    two = inputs.read_network(path, {**cfg_controls, "input_overrides": {"converter_current_multiple_pu": {"bess": 2.0}}})
    multiples = {c["kind"]: c["sc_reference"]["current_multiple_pu"] for c in two["converters"]}
    assert multiples["bess"] == 2.0 and multiples["pv"] == {c["kind"]: c["sc_reference"]["current_multiple_pu"] for c in plain["converters"]}["pv"]
    for data in (one, two):  # nothing else moves
        data = copy.deepcopy(data)
        for g, was in zip(data["external_grids"], plain["external_grids"]):
            g.update({k: was[k] for k in ("s_sc_min_mva", "s_sc_max_mva")})
        for c, was in zip(data["converters"], plain["converters"]):
            c["sc_reference"] = was["sc_reference"]
        assert data == plain
    assert json.loads(path.read_text(encoding="utf-8")) == plain  # the file is as it was
    with pytest.raises(ValueError, match="unknown input override"):
        inputs.read_network(path, {"input_overrides": {"line_length": 2.0}})


def test_the_capacitor_step_is_judged_again_from_the_stored_steps(cfg_controls):
    """One 5 Mvar group switched in, 0.0180 p.u. at the worst bus by the power flow.

    Grid connected the grid's impedance adds Q / S"k: 5 / 711.2 = 0.0070 p.u.
    with the lowest short-circuit power of the small network, 0.0250 in all
    and 0.0150 below the limit of 0.04. With 200 MVA it is 0.0430: over.
    Off grid nothing is added.
    """
    network = NetworkModel(mini.mini_model(), cfg_controls)
    rule = cfg_controls["capacitor_step"]
    assert rule["max_abs_dv_pu"] == 0.04 and rule["grid_connected_correction"] == "q_step_over_grid_short_circuit_power"
    s_grid = float(mini.mini_model()["external_grids"][0][rule["grid_short_circuit_power"]])
    row = {"pcc": "MINE", "cap_steps": "CAP_LOAD_I:in:1:0.018000@BUS_LOAD_10_I"}
    found = sensitivity.capacitor_step_verdict(row, network, cfg_controls)
    assert s_grid == 711.2 and found.passed and found.margin == pytest.approx(0.04 - 0.018 - 5.0 / 711.2, abs=1e-12)
    weak = copy.deepcopy(mini.mini_model())
    for grid in weak["external_grids"]:
        grid[rule["grid_short_circuit_power"]] = 200.0
    over = sensitivity.capacitor_step_verdict(row, NetworkModel(weak, cfg_controls), cfg_controls)
    assert not over.passed and over.margin == pytest.approx(0.04 - 0.018 - 0.025, abs=1e-12)
    island = sensitivity.capacitor_step_verdict({**row, "pcc": "ISLAND"}, network, cfg_controls)
    assert island.passed and island.margin == pytest.approx(0.022, abs=1e-12)
    # a group switched out lowers the voltages and the grid's part has that sign too; the largest of several steps is judged
    out = sensitivity.capacitor_step_verdict({"pcc": "MINE", "cap_steps": "CAP_LOAD_I:in:1:0.004000@B;CAP_LOAD_I:out:0:-0.018000@B"}, network, cfg_controls)
    assert out.margin == pytest.approx(0.04 - 0.018 - 5.0 / s_grid, abs=1e-12)
    none = sensitivity.capacitor_step_verdict({"pcc": "MINE", "cap_steps": ""}, network, cfg_controls)
    assert none.passed and none.margin is None and not none.evaluated


def base(order, covers, covered, exposure):
    return {"order": order, "order_and_levels": " > ".join(order), "topologies": {
        t: {"modes": covers[t], "scenarios_covered": covered[t], "coverage": covered[t] / 100.0, "weighted_exposure_h": exposure[t], "mode_count": len(covers[t])} for t in order}}


def test_a_changed_order_or_a_changed_cover_of_the_best_topology_is_sensitive():
    was = base(["T4", "T3"], {"T4": ["M1", "M2"], "T3": ["M1"]}, {"T4": 100, "T3": 90}, {"T4": 0.0, "T3": 40.0})
    same = sensitivity.compare(was, base(["T4", "T3"], {"T4": ["M2", "M1"], "T3": ["M5"]}, {"T4": 98, "T3": 90}, {"T4": 8.0, "T3": 40.0}))
    # fewer scenarios covered, another cover of the second topology: recorded, not what makes an assumption sensitive
    assert same["verdict"] == "robust" and (same["order_changed"], same["its_cover_changed"]) == (0, 0)
    assert (same["T4_change_of_scenarios_covered"], same["T4_change_of_coverage"], same["T4_change_of_weighted_exposure_h"]) == (-2, pytest.approx(-0.02), 8.0)
    cover = sensitivity.compare(was, base(["T4", "T3"], {"T4": ["M1", "M3"], "T3": ["M1"]}, {"T4": 100, "T3": 90}, {"T4": 0.0, "T3": 40.0}))
    assert cover["verdict"] == "sensitive" and (cover["order_changed"], cover["its_cover_changed"], cover["its_cover"]) == (0, 1, "M1;M3")
    order = sensitivity.compare(was, base(["T3", "T4"], {"T4": ["M1", "M2"], "T3": ["M1"]}, {"T4": 100, "T3": 90}, {"T4": 0.0, "T3": 40.0}))
    assert order["verdict"] == "sensitive" and (order["order_changed"], order["its_cover_changed"], order["order"]) == (1, 0, "T3 > T4")
    assert order["best_topology_of_the_base"] == "T4"  # the cover held against the base is that of the base's best topology


@pytest.fixture(scope="module")
def run(small_e3, cases_root, sections_root, tmp_path_factory):  # noqa: F811
    e3_out, _ = small_e3
    out, work = tmp_path_factory.mktemp("e5"), tmp_path_factory.mktemp("e5_work")
    summary = sensitivity.run(e3_out, cases_root, sections_root, out, work, topologies=("T1",), sections=SMALL,
                              only=("grid_short_circuit_power", "rated_short_circuit_current", "bess_current_multiple", "motor_start_power_factor", "droop"))
    return e3_out, out, work, summary


def test_judged_again_with_nothing_changed_the_matrix_is_the_one_of_e3(run):
    e3_out, _, work, _ = run
    assert (work / "base" / "T1" / "matrix.csv").read_bytes() == (e3_out / "T1" / "matrix.csv").read_bytes()


@pytest.mark.parametrize("case, label", [("grid_short_circuit_power", "only_711.2_mva"), ("grid_short_circuit_power", "only_1016_mva"), ("rated_short_circuit_current", "25_ka"),
                                         ("rated_short_circuit_current", "40_ka"), ("bess_current_multiple", "2.0")])
def test_judging_again_gives_the_matrix_of_a_whole_new_run(run, cases_root, sections_root, tmp_path, cfg_controls, case, label):
    """What is judged again from the stored cells is what E3 writes when it solves everything with the variant.

    Every cell has the same verdict and the same binding criterion. The
    margin is the stored one, rounded to six decimals, moved by the change
    of the correction: it can differ from the new run's in the last digit.
    """
    _, _, work, _ = run
    variant = sensitivity.cases(cfg_controls)[case]["variants"][label]
    e3.run(cases_root, sections_root, tmp_path, config=sensitivity.variant_config(cfg_controls, variant), topologies=("T1",), sections=SMALL)
    again, whole = (list(csv.reader(open(path / "T1" / "matrix.csv", encoding="utf-8", newline=""))) for path in (work / case / label, tmp_path))
    assert len(again) == len(whole) == 89 and again[0] == whole[0]
    for one, other in zip(again[1:], whole[1:]):
        assert len(one) == len(other)
        for a, b in zip(one, other):
            if a != b:
                (verdict_a, _, margin_a), (verdict_b, _, margin_b) = a.partition("|"), b.partition("|")
                assert verdict_a == verdict_b and float(margin_a) == pytest.approx(float(margin_b), abs=2e-6), (one[0], a, b)


def test_the_findings_are_written_one_row_per_value(run):
    _, out, _, summary = run
    with open(out / "sensitivity.csv", encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [(r["case"], r["variant"]) for r in rows] == [("grid_short_circuit_power", "only_711.2_mva"), ("grid_short_circuit_power", "only_1016_mva"), ("rated_short_circuit_current", "25_ka"),
                                                         ("rated_short_circuit_current", "40_ka"), ("motor_start_power_factor", "0.15"), ("motor_start_power_factor", "0.30"),
                                                         ("bess_current_multiple", "1.2"), ("bess_current_multiple", "2.0"), ("droop", "2_percent"), ("droop", "5_percent")]
    judged = [r for r in rows if r["case"] != "droop"]
    assert all(r["verdict"] in {"robust", "sensitive"} and r["verdict"] == ("sensitive" if "1" in (r["order_changed"], r["its_cover_changed"]) else "robust") for r in judged)
    assert all(r["verdict"] == "" and "e6" in r["note"] for r in rows if r["case"] == "droop")  # recorded with the droop results
    for r in judged:
        assert int(r["T1_change_of_scenarios_covered"]) == int(r["T1_scenarios_covered"]) - summary["base"]["topologies"]["T1"]["scenarios_covered"]
    assert set(summary["sensitive"]) | set(summary["robust"]) == {"grid_short_circuit_power", "rated_short_circuit_current", "bess_current_multiple", "motor_start_power_factor"}
    for name in summary["sensitive"]:
        assert any(r["verdict"] == "sensitive" for r in rows if r["case"] == name)
    # with 25 kA cells that were within 31.5 kA are over the rating: no fewer cells fail, none passes that failed
    cells = summary["cases"]["rated_short_circuit_current"]["variants"]
    assert cells["25_ka"]["cells"]["T1"]["cells_passed"] <= summary_cells(run) <= cells["40_ka"]["cells"]["T1"]["cells_passed"]


def summary_cells(run):
    with open(run[0] / "T1" / "cells.csv", encoding="utf-8", newline="") as stream:
        return sum(row["passed"] == "1" for row in csv.DictReader(stream))


def test_the_motor_start_is_solved_again_with_the_other_power_factor(run):
    _, _, _, summary = run
    variants = summary["cases"]["motor_start_power_factor"]["variants"]
    base_motor = summary["base"]["topologies"]["T1"]["motor_start"]
    low, high = (variants[k]["topologies"]["T1"]["motor_start"] for k in ("0.15", "0.30"))
    assert low["scenarios"] == high["scenarios"] == base_motor["scenarios"]
    # a starting current that is more reactive drops the voltage further
    assert low["lowest_voltage_pu_in_cover_modes"] <= base_motor["lowest_voltage_pu_in_cover_modes"] <= high["lowest_voltage_pu_in_cover_modes"]
    assert variants["0.15"]["topologies"]["T1"]["modes"] == summary["base"]["topologies"]["T1"]["modes"]  # the matrix is that of E3


def test_the_result_names_what_it_rests_on(run):
    _, out, _, summary = run
    stored = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert stored == json.loads(json.dumps(summary))
    assert stored["basis"] == json.loads(json.dumps(provenance.basis())) and stored["basis"]["criteria"]["version"] == "1.7"
    assert set(stored["inputs"]) == {"e3", "cases", "sections"} and stored["config"]["values"]["version"] == "1.7"
    assert stored["sections"] == sorted(SMALL)


def test_a_recompute_solves_the_matrix_with_the_variant(small_e3, cases_root, sections_root, tmp_path, cfg_controls):  # noqa: F811
    """The tap range: the matrix in the work directory is the one E3 writes with +/-2 steps."""
    e3_out, _ = small_e3
    summary = sensitivity.run(e3_out, cases_root, sections_root, None, tmp_path / "work", topologies=("T1",), sections=SMALL, only=("tap_range",))
    assert list(summary["cases"]) == ["tap_range"] and set(summary["cases"]["tap_range"]["variants"]) == {"2_steps_each_side", "4_steps_each_side"}
    variant = sensitivity.cases(cfg_controls)["tap_range"]["variants"]["2_steps_each_side"]
    e3.run(cases_root, sections_root, tmp_path / "e3", config=sensitivity.variant_config(cfg_controls, variant), topologies=("T1",), sections=SMALL)
    assert (tmp_path / "work" / "tap_range" / "2_steps_each_side" / "T1" / "matrix.csv").read_bytes() == (tmp_path / "e3" / "T1" / "matrix.csv").read_bytes()
    assert not (tmp_path / "work" / "tap_range" / "2_steps_each_side" / "T1" / "cells.csv").exists()
    # the E3 run says that its tap control never came near either range: no cell is solved for this
    cells = summary["cases"]["tap_range"]["variants"]["2_steps_each_side"]["cells"]
    assert cells["T1"] == {"cells_solved": 0} and "no cell solved again" in cells["how"]
    # solved in full, cell by cell, it is the same matrix
    full = sensitivity.run(e3_out, cases_root, sections_root, None, tmp_path / "full", topologies=("T1",), sections=SMALL, only=("tap_range",), full=True)
    cells = full["cases"]["tap_range"]["variants"]["2_steps_each_side"]["cells"]
    assert cells["T1"]["cells_solved"] > 0 and cells["how"] == "every cell solved again"
    assert (tmp_path / "full" / "tap_range" / "2_steps_each_side" / "T1" / "matrix.csv").read_bytes() == (tmp_path / "e3" / "T1" / "matrix.csv").read_bytes()
    assert full["cases"]["tap_range"]["verdict"] == summary["cases"]["tap_range"]["verdict"]


@pytest.mark.parametrize("case, label, how", [
    ("pcc_power_factor", "0.90", "the island modes as in the E3 run"),
    ("voltage_35kv_normal", "plus_minus_5_percent", "the others as in the E3 run"),
])
def test_a_recompute_of_a_part_gives_the_matrix_of_a_whole_new_run(small_e3, cases_root, sections_root, tmp_path, cfg_controls, case, label, how):  # noqa: F811
    """A value that reaches a part of the matrix: that part solved and put into the matrix of E3 is what E3 writes with the value."""
    e3_out, _ = small_e3
    summary = sensitivity.run(e3_out, cases_root, sections_root, None, tmp_path / "work", topologies=("T1",), sections=SMALL, only=(case,))
    variant = sensitivity.cases(cfg_controls)[case]["variants"][label]
    whole = e3.run(cases_root, sections_root, tmp_path / "e3", config=sensitivity.variant_config(cfg_controls, variant), topologies=("T1",), sections=SMALL)
    assert (tmp_path / "work" / case / label / "T1" / "matrix.csv").read_bytes() == (tmp_path / "e3" / "T1" / "matrix.csv").read_bytes()
    cells = summary["cases"][case]["variants"][label]["cells"]
    assert how in cells["how"] and 0 < cells["T1"]["cells_solved"] < whole["topologies"]["T1"]["cells"]


def test_what_a_variant_reaches(tmp_path):
    """The part to solve follows the key a variant sets; anything not known to reach less is solved whole."""
    part = lambda variant, **kw: sensitivity.part_to_solve(variant, tmp_path, ("T1",), **kw)[0]  # noqa: E731
    assert part({"set": {"pcc_power_factor_min.value": 0.9}}) == "grid_connected_modes"
    assert part({"set": {"voltage.normal.35": {"upper": 0.05, "lower": -0.05}}}) == "normal_tier"
    assert part({"set": {"voltage.normal.35": {}, "pcc_power_factor_min.value": 0.9}}) == "all"  # two parts: the whole
    assert part({"set": {"capacitor_control.island": "x"}}) == "all" and part({"input_overrides": {}}) == "all"
    assert part({"set": {"pcc_power_factor_min.value": 0.9}}, full=True) == "all"
    # the tap range: only on the word of the E3 run, for every topology
    tap = {"set": {"tap_control.steps_each_side": 2}}
    assert part(tap) == "all"  # an E3 run from before the file existed
    (tmp_path / "T1").mkdir()
    found = {"steps_each_side": 3, "transformers": 2, "cells": 10, "tap_abs_max": 1, "tap_rounds_max": 2, "cells_blocked": 0}
    (tmp_path / "T1" / e3.TAP_RANGE_FILE).write_text(json.dumps(found), encoding="utf-8")
    assert part(tap) is None and part(tap, full=True) == "all"
    assert sensitivity.part_to_solve(tap, tmp_path, ("T1", "T2"))[0] == "all"  # T2 has no file
    (tmp_path / "T1" / e3.TAP_RANGE_FILE).write_text(json.dumps({**found, "tap_abs_max": 3}), encoding="utf-8")
    assert part(tap) == "all"
