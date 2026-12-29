"""E3 on the published inputs: a small matrix with controls, the Ik max scan, and the checks behind them."""

from __future__ import annotations

import copy
import csv
import json

import pytest

from perunit_study import config as config_module
from perunit_study import e2, e3, inputs, sc
from perunit_study.control import solve_with_controls
from perunit_study.kernel import Kernel
from perunit_study.model import NetworkModel

SMALL = ("S001", "S004")  # grid connected at peak load; islanded on the generator


@pytest.fixture(scope="session")
def small_e3(cases_root, sections_root, tmp_path_factory):
    out = tmp_path_factory.mktemp("e3")
    return out, e3.run(cases_root, sections_root, out, topologies=("T1",), sections=SMALL)


def test_small_matrix_has_the_recorded_outcome(small_e3):
    """2 sections x 4 grid states x 11 events on T1. A change here is a change of results: explain it."""
    _, summary = small_e3
    t1 = summary["topologies"]["T1"]
    assert (t1["scenarios"], t1["modes"], t1["cells"]) == (88, 6, 352)
    # 2026-12-08: off grid one generator per island, rated 10.5 kV. The off-grid mode with the 10 kV tie open
    # is within the rating now (it was 200 cells and 82 scenarios with both generators running)
    # 2026-12-08, later: x"d of the generators 0.18 p.u. as required of them (0.15 in the file). The off-grid mode
    # with the 10 kV tie closed is within the rating too (it was 224 cells, 64 of them failing the short circuit)
    # 2026-12-08, later still: the power factor at the PCC is a criterion. 4 cells fail it and nothing else (it was 256 cells):
    # after a fault of the only 35 kV bus of the new-energy station no storage converter is left to feed in reactive power
    assert (t1["cells_passed"], t1["scenarios_covered"]) == (260, 88)  # 252 before the main transformers got 130 % after a contingency
    # 24 cells are over the rating. The 8 cells that loaded a main transformer above 100 % after an outage are within its 130 % now
    assert t1["failed_cells_by_binding_criterion"] == {"interlock": 64, "pcc_power_factor": 4, "short_circuit": 24}
    assert "power_flow" not in t1["failed_cells_by_criterion"]


def test_controls_before_and_after(small_e3, cases_root, sections_root):
    _, summary = small_e3
    effect = summary["topologies"]["T1"]["control_effect"]
    assert effect["cells"] == {"fail_to_fail": 64, "fail_to_pass": 6, "pass_to_pass": 282}  # no cell is lost to the controls
    assert effect["fail_to_pass_by_baseline_binding_criterion"] == {"voltage": 6} and effect["pass_to_fail_by_criterion"] == {}
    assert (effect["scenarios_covered_baseline"], effect["scenarios_covered_with_controls_without_added_criteria"], effect["scenarios_covered_with_controls"]) == (88, 88, 88)
    assert (effect["cells_failing_short_circuit_only"], effect["cells_failing_peak_current"], effect["cells_failing_capacitor_step"]) == (24, 0, 0)
    assert (effect["cells_failing_pcc_power_factor"], effect["cells_failing_pcc_power_factor_only"], effect["scenarios_covered_without_pcc_power_factor"]) == (4, 4, 88)
    assert effect["cells_failing_added_criteria_only"] == 28
    # the baseline inside the E3 run is the matrix E2 gives
    alone = e2.run(cases_root, sections_root, None, topologies=("T1",), sections=SMALL)["topologies"]["T1"]
    baseline = summary["topologies"]["T1"]["baseline_without_controls"]
    assert (alone["cells_passed"], alone["scenarios_covered"]) == (baseline["cells_passed"], baseline["scenarios_covered"]) == (282, 88)
    assert alone["failed_cells_by_binding_criterion"] == baseline["failed_cells_by_binding_criterion"]
    control = summary["topologies"]["T1"]["control"]
    assert (control["cells_with_control"], control["cells_not_at_rest"], control["cells_with_capacitors_in"], control["cells_with_taps_moved"]) == (288, 12, 160, 52)  # 2026-12-09: 164 before; four cells with no exchange at the PCC no longer step a capacitor on numerical noise
    # 2026-12-08: off grid the storage converters hold the 35 kV bus of their section, not their terminals. In these two
    # sections that moves the voltages by 2e-4 to 4e-4 p.u. and changes no verdict; no converter reaches a reactive limit
    assert (control["cells_with_bess_regulation"], control["cells_with_a_bess_at_its_reactive_limit"], control["cells_with_a_bus_not_held"]) == (144, 0, 0)
    # grid connected the storage converters feed in what the capacitors leave: 44 cells, 3.35 Mvar at most
    assert control["cells_with_grid_bess_reactive_power"] == 44 and control["largest_grid_bess_reactive_power_mvar"] == pytest.approx(3.348, abs=1e-3)
    assert control["notes"]["no storage converter for reactive power"] == 4


def test_outputs_and_their_provenance(small_e3):
    out, summary = small_e3
    with open(out / "T1" / "cells.csv", encoding="utf-8", newline="") as stream:
        cells = list(csv.DictReader(stream))
    assert len(cells) == 352
    for column in ("vm_min_before_control_pu", "capacitors_in", "taps", "control_at_rest", "pcc_power_factor", "ik_max_ka", "short_circuit_margin", "short_circuit_detail",
                   "cap_step_dv_max_pu", "cap_step_dv_own_bus_max_pu", "cap_steps", "cap_step_dv_judged_pu", "cap_step_correction_pu", "capacitor_step_margin",
                   "ip_max_ka", "peak_current_margin", "vm_min_not_judged_pu", "vm_max_not_judged_pu", "bess_regulation"):
        assert column in cells[0], column
    with open(out / "T1" / "control_effect.csv", encoding="utf-8", newline="") as stream:
        changed = list(csv.DictReader(stream))
    assert len(changed) == 6 and {r["after"] for r in changed} == {"P"}
    first = changed[0]  # an islanded mode in the grid-connected peak section: 0.931 p.u. before the controls
    assert first["scenario"] == "S001|BOTH|NONE" and first["mode"] == "T1-M03" and first["before"] == "F:voltage"
    assert float(first["vm_min_before_pu"]) < 0.97 < float(first["vm_min_after_pu"])
    held = {c["bess_regulation"] for c in cells if c["pcc"] == "ISLAND" and c["bess_regulation"]}
    assert held == {"BUS_NEW_35:held"} and not any(c["bess_regulation"] for c in cells if c["pcc"] != "ISLAND")
    # framework 5.2: the voltage change of one capacitor step, recorded for grid-connected and off-grid cells alike
    steps = summary["topologies"]["T1"]["capacitor_step"]
    recorded = [c for c in cells if c["cap_steps"]]
    assert steps["power_flows"] == sum(int(c["cap_step_solves"]) for c in cells) == steps["grid_connected"]["steps"] + steps["island"]["steps"] > 0
    assert {c["pcc"] for c in recorded} == {"MINE", "NEW", "ISLAND"} and steps["grid_connected"]["without_solution"] == steps["island"]["without_solution"] == 0
    assert 0.0 < abs(steps["island"]["largest_change_pu"]) < 0.05 and 0.0 < abs(steps["grid_connected"]["largest_change_pu"]) < 0.05
    with open(out / "T1" / "capacitor_step.csv", encoding="utf-8", newline="") as stream:
        by_group = list(csv.DictReader(stream))
    assert sum(int(r["cells"]) for r in by_group) == steps["power_flows"] and {r["direction"] for r in by_group} == {"in", "out"}
    assert max(abs(float(r["dv_max_pu"])) for r in by_group) == pytest.approx(max(abs(steps["island"]["largest_change_pu"]), abs(steps["grid_connected"]["largest_change_pu"])), abs=1e-6)
    assert summary["config"]["values"]["controls"]["enabled"] is True
    assert summary["config"]["values"]["tap_control"]["deadband_pu"] == 0.0125
    assert set(summary["inputs"]) == {"cases", "sections"} and summary["versions"]["pandapower"] == "3.5.6"


def test_a_second_run_writes_the_same_bytes(small_e3, cases_root, sections_root, tmp_path):
    out, _ = small_e3
    e3.run(cases_root, sections_root, tmp_path, topologies=("T1",), sections=("S004",))
    again = tmp_path / "again"
    e3.run(cases_root, sections_root, again, topologies=("T1",), sections=("S004",), processes=2)  # in parallel, in pieces
    for name in ("summary.json", "T1/matrix.csv", "T1/cells.csv", "T1/ik_max.csv", "T1/ik_min.csv", "T1/control_effect.csv", "T1/capacitor_step.csv"):
        assert (again / name).read_bytes() == (tmp_path / name).read_bytes(), name
    assert (tmp_path / "T1" / "ik_max.csv").read_bytes() == (out / "T1" / "ik_max.csv").read_bytes()  # the scan does not depend on the sections


def test_ik_max_scan_of_t1(small_e3):
    out, summary = small_e3
    scan = summary["topologies"]["T1"]["short_circuit_scan"]
    assert (scan["cases"], scan["not_allowed"], scan["failing"], scan["with_converter_fed_buses"]) == (66, 16, 6, 4)
    # parts fed by converters alone are judged by their upper bound, sum of k x In: 4.52 kA at 35 kV at the most (all eight: 274.08 MVA of k x Sn)
    assert scan["failing_peak_current"] == 0 and scan["highest_converter_bound_ka"] == pytest.approx(4.5211, abs=1e-4)
    # 21.9683 and 33.7872 kA until 2026-12-29: what the converters add is summed by magnitude since (docs/reports/M2S.md, difference 13)
    assert scan["highest_ik_max_35kv_ka"] == pytest.approx(21.9689, abs=1e-4) and scan["highest_ik_max_10kv_ka"] == pytest.approx(33.7880, abs=1e-4)
    with open(out / "T1" / "ik_max.csv", encoding="utf-8", newline="") as stream:
        rows = {(r["event"], r["mode"]): r for r in csv.DictReader(stream)}
    # grid connected, 10 kV tie open: within the rating; tie closed, both transformers feed the fault: above it
    assert rows[("NONE", "T1-M01")]["passed"] == "1" and float(rows[("NONE", "T1-M01")]["ik_max_10kv_ka"]) == pytest.approx(21.054, abs=1e-3)
    assert rows[("NONE", "T1-M04")]["passed"] == "0" and float(rows[("NONE", "T1-M04")]["ik_max_10kv_ka"]) == pytest.approx(33.79, abs=1e-2)
    # off grid, one generator with x"d = 0.18: 28.80 kA with the 10 kV tie open, 29.79 kA with it closed (all eight converters feed in)
    assert rows[("NONE", "T1-M03")]["passed"] == "1" and float(rows[("NONE", "T1-M03")]["ik_max_10kv_ka"]) == pytest.approx(28.800, abs=1e-3)
    assert rows[("NONE", "T1-M06")]["passed"] == "1" and float(rows[("NONE", "T1-M06")]["ik_max_10kv_ka"]) == pytest.approx(29.787, abs=1e-3)


def test_lowest_currents_ratio_and_capacitive_current_are_recorded(small_e3):
    """Recorded, not judged (confirmed 2026-12-08): the scan of the lowest currents of T1."""
    out, summary = small_e3
    low = summary["topologies"]["T1"]["min_short_circuit_scan"]
    assert low["record_only"] is True and (low["grid_connected"]["cases"], low["island"]["cases"]) == (28, 22)
    # with a grid: 9.46 kA at the end of a collector line, the grid at 711.2 MVA and the cables at their end temperature
    assert low["grid_connected"]["lowest_ik_min_sources_35kv_ka"] == pytest.approx(9.465, abs=1e-3)
    assert low["grid_connected"]["lowest_scr_min"] == pytest.approx(3.268, abs=1e-3)  # against all eight converters, 203.2 MVA
    # off grid one generator is the only voltage source: 1.79 kA at 35 kV, a ratio below one. Until 2026-12-29 1.859 kA
    # and 0.568: the generator's impedance had the factor K_G in it, which is for the highest currents (difference 19)
    assert low["island"]["lowest_ik_min_sources_35kv_ka"] == pytest.approx(1.795, abs=1e-3) and low["island"]["lowest_scr_min"] == pytest.approx(0.548, abs=1e-3)
    # 10.8 km of 35 kV cable: 49 A; the 10 kV has no cable in the model, which is no data and not zero
    assert low["grid_connected"]["highest_capacitive_current_35kv_a"] == pytest.approx(49.075, abs=1e-3)
    assert low["grid_connected"]["highest_capacitive_current_10kv_a"] == "no data"
    with open(out / "T1" / "ik_min.csv", encoding="utf-8", newline="") as stream:
        rows = {(r["event"], r["mode"]): r for r in csv.DictReader(stream)}
    assert len(rows) == 66 and sum(r["allowed"] == "1" for r in rows.values()) == 50
    first = rows[("NONE", "T1-M01")]
    assert (first["scr_bus"], first["scr_converter_mva"], first["capacitive_current_10kv_a"]) == ("BUS_NEW_35", "203.2000", "no data")
    assert float(first["ik_min_sources_10kv_ka"]) < 21.054  # below the highest current of the same mode


def test_power_factor_at_the_pcc_is_judged_by_the_reactive_power_drawn(small_e3):
    """Confirmed 2026-12-08: a criterion, after the storage converters made up what the capacitors leave."""
    _, summary = small_e3
    pf = summary["topologies"]["T1"]["pcc_power_factor"]
    assert pf["judged"] is True and pf["target"] == 0.95
    # the ratio itself is below 0.95 in 72 cells, all of them exchanging less than 1 MW: it says little there.
    # The criterion judges the reactive power drawn, with 0.01 Mvar of tolerance, and leaves reactive power sent back alone
    assert (pf["cells_grid_connected_with_solution"], pf["cells_below_target"], pf["cells_below_target_that_pass"]) == (112, 72, 44)
    assert pf["below_target_by_abs_p_mw"] == {"<1": 72, "1-5": 0, "5-10": 0, "10-20": 0, ">=20": 0}
    assert pf["below_target_drawing_q"] + pf["below_target_returning_q"] == 72
    assert pf["cells_failing_the_criterion"] == 4 and pf["largest_shortfall_mvar"] == pytest.approx(2.439, abs=1e-3)


def test_short_circuit_agrees_with_pandapower_where_the_comparison_holds(cases_root, cfg_controls, kernel):
    """Grid-connected modes of T4, every converter and motor in: perunit against pandapower 3.5.6.

    What the converters add is the sum of what each adds alone, by magnitude
    (framework 7.2, and formula (34) of IEC 60909-0:2016 as others quote it).
    pandapower adds the converters among themselves as phasors, which is a
    little less, so it is asked for each of them alone. Off grid the
    generators are checked by hand and, both on one bus, against pandapower
    as well.
    """
    import pandapower.shortcircuit as pp_sc

    base = cases_root / inputs.TOPOLOGY_DIR / "T4"
    network = NetworkModel(inputs.read_json(base / "network.json"), cfg_controls)
    modes = {m.id: m for m in inputs.read_modes(base / "modes.csv", network.pcc_switches)}
    events = {e.id: e for e in inputs.read_events(base / "n1.csv")}
    captured = []

    class Spy(Kernel):
        def short_circuit(self, net, **options):
            captured.append(copy.deepcopy(net))
            super().short_circuit(net, **options)

    def by_pandapower(net, converters):
        net = copy.deepcopy(net)
        net.sgen["in_service"] = net.sgen.index.isin(converters)
        pp_sc.calc_sc(net, case="max")
        return net.res_bus_sc.ikss_ka

    spy = Spy.from_cases(cases_root)
    worst = 0.0
    short_of_the_sum = 0.0
    for mode, event in (("T4-M07", "NONE"), ("T4-M10", "NONE"), ("T4-M10", "OUT_TR_MAIN_I"), ("T4-M22", "OUT_LINE_STATION_II")):
        found = sc.ik_max(network, network.initial_state(modes[mode].switches, config=cfg_controls), events[event], config=cfg_controls, kernel=spy)
        reference = captured[-1]
        converters = list(reference.sgen.index[reference.sgen.in_service.astype(bool)])
        assert len(converters) >= 4
        sources = by_pandapower(reference, [])
        summed = sources + sum(by_pandapower(reference, [one]) - sources for one in converters)
        together = by_pandapower(reference, converters)
        for bus, value in found.ik_ka.items():
            index = reference.tr4_metadata["ac_bus_indices"][bus]
            worst = max(worst, abs(value - float(summed[index])))
            short_of_the_sum = max(short_of_the_sum, float(summed[index] - together[index]))
            assert summed[index] > together[index] - 1e-9
        assert len(found.ik_ka) >= 10
    assert worst < 1e-9
    assert 1e-4 < short_of_the_sum < 5e-3  # kA: what adding phasors leaves out here

    # the corrected inputs hold what is required of the generators: both rated 10.5 kV, x"d = 0.18 p.u.
    assert {(g["vn_kv"], g["xdss_pu"]) for g in network.data["generators"]} == {(10.5, 0.18)}
    assert cfg_controls["short_circuit"]["generator_xdss_pu"] == cfg_controls["short_circuit"]["generator_vn_kv"] == "network"
    # one generator per island, as the file has it, nothing else feeding. By hand, x"d = 0.18 p.u. on 33.75 MVA and 10.5 kV:
    # Z = |0.0075 + j0.18| x 10.5^2 / 33.75 = 0.58851 ohm; K_G = 10 / 10.5 x 1.1 / (1 + 0.18 x 0.6) = 0.94550;
    # I"k = 1.1 x 10 / (sqrt 3 x 0.94550 x 0.58851) = 11.4134 kA, whichever of the two runs
    cfg = copy.deepcopy(cfg_controls)
    cfg["short_circuit"]["sources"].update(converters="out", motors="out")
    island = network.initial_state(modes["T4-M06"].switches, config=cfg)
    required = sc.ik_max(network, island, events["NONE"], config=cfg, kernel=spy)
    assert required.ik_ka["BUS_LOAD_10_I"] == pytest.approx(11.4134, abs=2e-4)
    # the two generators on one bus (not an allowed state; a check of the sum): twice that, and pandapower agrees
    # now that both have one rated voltage (with 10.0 and 10.5 kV it corrected both by one factor and was 0.7 kA off)
    both_cfg = copy.deepcopy(cfg)
    both_cfg["short_circuit"]["sources"]["generators_island"] = "all_in_service"
    both_cfg["interlocks"]["forbid_parallel_generators"] = False
    both = sc.ik_max(network, island, events["NONE"], config=both_cfg, kernel=spy)
    assert both.ik_ka["BUS_LOAD_10_I"] == pytest.approx(2 * 11.4134, abs=2e-3)
    reference = captured[-1]
    pp_sc.calc_sc(reference, case="max")
    assert float(reference.res_bus_sc.at[reference.tr4_metadata["ac_bus_indices"]["BUS_LOAD_10_I"], "ikss_ka"]) == pytest.approx(both.ik_ka["BUS_LOAD_10_I"], abs=1e-9)
    # a configured value takes the place of the file's: x"d = 0.15 p.u. (what the file held before the correction):
    # Z = |0.0075 + j0.15| x 10.5^2 / 33.75 = 0.49061 ohm; K_G = 10 / 10.5 x 1.1 / (1 + 0.15 x 0.6) = 0.96112;
    # I"k = 1.1 x 10 / (sqrt 3 x 0.96112 x 0.49061) = 13.4685 kA
    cfg["short_circuit"]["generator_xdss_pu"] = 0.15
    one = sc.ik_max(network, island, events["NONE"], config=cfg, kernel=spy)
    assert one.ik_ka["BUS_LOAD_10_I"] == pytest.approx(13.4685, abs=2e-4)


def test_rewritten_network_equals_a_freshly_built_one_with_controls(cases_root, sections_root, cfg_controls, kernel):
    fresh = Kernel.from_cases(cases_root, cache=False)
    base = cases_root / inputs.TOPOLOGY_DIR / "T4"
    network = NetworkModel(inputs.read_json(base / "network.json"), cfg_controls)
    modes = {m.id: m for m in inputs.read_modes(base / "modes.csv", network.pcc_switches)}
    events = {e.id: e for e in inputs.read_events(base / "n1.csv")}
    sections = {s.id: s for s in inputs.read_sections(sections_root / inputs.SECTIONS_FILE)}
    for section, mode, event in (("S001", "T4-M07", "NONE"), ("S004", "T4-M06", "NONE"), ("S005", "T4-M03", "OUT_TR_MAIN_II"), ("S001", "T4-M10", "OUT_TR_MAIN_I")):
        state = network.initial_state(modes[mode].switches, config=cfg_controls)
        a, state_a, log_a = solve_with_controls(network, state, sections[section].dispatch_mw, events[event], config=cfg_controls, kernel=kernel)
        b, state_b, log_b = solve_with_controls(network, state, sections[section].dispatch_mw, events[event], config=cfg_controls, kernel=fresh)
        assert state_a == state_b and a.converged and b.converged and log_a.solves == log_b.solves, (section, mode, event)
        assert a.bus_vm_pu.keys() == b.bus_vm_pu.keys()
        assert all(abs(a.bus_vm_pu[k] - b.bus_vm_pu[k]) <= 1e-9 for k in a.bus_vm_pu), (section, mode, event)


def test_the_short_way_to_the_solver_gives_what_runpp_gives(cases_root, sections_root, cfg_controls, monkeypatch):
    # Kernel.run_power_flow keeps the solver's arrays in step with the tables instead of converting them for every
    # solve. Here every solve first holds the kept arrays against a fresh conversion, and the results are held
    # against those of perunit.runpp on the same sequence of cases, to the last digit.
    monkeypatch.setenv("PERUNIT_STUDY_CHECK_TABLES", "1")
    short, plain = Kernel.from_cases(cases_root), Kernel.from_cases(cases_root, fast=False)
    base = cases_root / inputs.TOPOLOGY_DIR / "T4"
    network = NetworkModel(inputs.read_json(base / "network.json"), cfg_controls)
    modes = {m.id: m for m in inputs.read_modes(base / "modes.csv", network.pcc_switches)}
    events = {e.id: e for e in inputs.read_events(base / "n1.csv")}
    sections = {s.id: s for s in inputs.read_sections(sections_root / inputs.SECTIONS_FILE)}
    for section, mode, event in (
        ("S001", "T4-M07", "NONE"), ("S004", "T4-M06", "NONE"), ("S005", "T4-M03", "OUT_TR_MAIN_II"), ("S002", "T4-M15", "OUT_LINE_STATION_I"),
        ("S003", "T4-M12", "BUSFAULT_BUS_LOAD_35_I"), ("S001", "T4-M10", "OUT_TR_MAIN_I"), ("S001", "T4-M07", "NONE"),
    ):
        state = network.initial_state(modes[mode].switches, config=cfg_controls)
        a, state_a, log_a = solve_with_controls(network, state, sections[section].dispatch_mw, events[event], config=cfg_controls, kernel=short)
        b, state_b, log_b = solve_with_controls(network, state, sections[section].dispatch_mw, events[event], config=cfg_controls, kernel=plain)
        assert repr(a) == repr(b) and state_a == state_b and repr(log_a) == repr(log_b), (section, mode, event)


def test_e3_is_the_run_with_controls(cases_root, sections_root):
    with pytest.raises(config_module.ConfigError, match="controls"):
        e3.run(cases_root, sections_root, None, config=config_module.without_controls(config_module.load()), topologies=("T1",), sections=("S001",))


# --- solving less: a case once for the scenarios that share it, a part of the matrix, the range of the tap changers ---

def test_a_case_solved_once_for_its_scenarios_gives_the_same_files(small_e3, cases_root, sections_root, tmp_path, cfg_controls):
    """Four grid states share a case off grid; solved once, the matrix and the cells are byte for byte those of E3."""
    out, _ = small_e3
    controlled, baseline = e3.evaluate("T1", cases_root, sections_root, cfg_controls, sections=SMALL, reuse=True, with_baseline=False)
    assert not baseline.cells
    e2.write(controlled, tmp_path, cfg_controls)
    for name in ("matrix.csv", "cells.csv"):
        assert (tmp_path / name).read_bytes() == (out / "T1" / name).read_bytes()
    assert len({id(c) for c in controlled.cells.values()}) < len(controlled.cells)  # cells were shared


def test_e3_solved_cell_by_cell_writes_the_same_files(small_e3, cases_root, sections_root, tmp_path):
    """E3 solves a shared case once (2026-12-09); ``full`` is the check: every file byte for byte the same."""
    out, _ = small_e3
    e3.run(cases_root, sections_root, tmp_path, topologies=("T1",), sections=SMALL, full=True)
    names = sorted(p.relative_to(out) for p in out.rglob("*") if p.is_file())
    assert names == sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*") if p.is_file()) and len(names) >= 5
    for name in names:
        assert (tmp_path / name).read_bytes() == (out / name).read_bytes(), name


@pytest.mark.parametrize("scope", ["island_modes", "grid_connected_modes", "normal_tier"])
def test_a_part_of_the_matrix_put_into_the_stored_one_gives_the_same_file(small_e3, cases_root, sections_root, tmp_path, cfg_controls, scope):
    out, _ = small_e3
    part, _ = e3.evaluate("T1", cases_root, sections_root, cfg_controls, sections=SMALL, reuse=True, scope=scope, with_baseline=False)
    with open(out / "T1" / "cells.csv", encoding="utf-8", newline="") as stream:
        stored = list(csv.DictReader(stream))
    island = {(r["scenario"], r["mode"]) for r in stored if r["pcc"] == "ISLAND"}
    if scope == "island_modes":
        assert set(part.cells) == island
    elif scope == "grid_connected_modes":
        assert set(part.cells) == {(r["scenario"], r["mode"]) for r in stored} - island
    assert 0 < len(part.cells) < len(stored)
    e2.write_merged(out / "T1" / "matrix.csv", part, tmp_path / "matrix.csv")
    assert (tmp_path / "matrix.csv").read_bytes() == (out / "T1" / "matrix.csv").read_bytes()
    with pytest.raises(ValueError, match="unknown scope"):
        e2.build_matrix("T1", cases_root, sections_root, cfg_controls, scope="some")


def test_the_use_of_the_tap_range_is_written_beside_the_matrix(small_e3):
    out, _ = small_e3
    found = json.loads((out / "T1" / e3.TAP_RANGE_FILE).read_text(encoding="utf-8"))
    with open(out / "T1" / "cells.csv", encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert found["steps_each_side"] == 3 and found["transformers"] == 2 and found["cells"] == len(rows)
    # the furthest step tried is at least the furthest step kept
    kept = max((abs(int(item.split("=")[1])) for r in rows for item in filter(None, r["taps"].split(";"))), default=0)
    assert kept <= found["tap_abs_max"] <= 3
    assert not {"tap_abs_max", "tap_rounds_max", "tap_blocked"} & set(rows[0])  # cells.csv keeps its columns


def test_whether_another_tap_range_gives_the_same_matrix():
    """By hand, two transformers: a run that tried step 1 and took two passes, in a range of 3 steps each side."""
    found = {"steps_each_side": 3, "transformers": 2, "cells": 10, "tap_abs_max": 1, "tap_rounds_max": 2, "cells_blocked": 0}
    assert all(e3.same_with_tap_range(found, n) for n in (1, 2, 3, 4, 8))
    assert not e3.same_with_tap_range(found, 0)  # step 1 would be refused
    assert not e3.same_with_tap_range({**found, "tap_abs_max": 3}, 2)
    # the passes are bounded by 2 * steps * transformers + 1: seven passes do not fit a range of one step (five)
    assert not e3.same_with_tap_range({**found, "tap_rounds_max": 7}, 1) and e3.same_with_tap_range({**found, "tap_rounds_max": 7}, 2)
    # a step refused, or the passes run out: a wider range may go on, a narrower one is judged by what was tried
    held = {**found, "tap_abs_max": 3, "cells_blocked": 1}
    assert not e3.same_with_tap_range(held, 4) and not e3.same_with_tap_range(held, 2) and e3.same_with_tap_range(held, 3)
