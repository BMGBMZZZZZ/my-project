"""E3 on the published inputs: a small matrix with controls, the Ik max scan, and the checks behind them."""

from __future__ import annotations

import copy
import csv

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
    assert (t1["cells_passed"], t1["scenarios_covered"]) == (256, 88)
    # 32 cells are over the rating; 8 of them overload a transformer as well, which is the criterion named first
    assert t1["failed_cells_by_binding_criterion"] == {"interlock": 64, "short_circuit": 24, "trafo_loading": 8}
    assert "power_flow" not in t1["failed_cells_by_criterion"]


def test_controls_before_and_after(small_e3, cases_root, sections_root):
    _, summary = small_e3
    effect = summary["topologies"]["T1"]["control_effect"]
    assert effect["cells"] == {"fail_to_fail": 72, "fail_to_pass": 14, "pass_to_pass": 266}  # no cell is lost to the controls
    assert effect["fail_to_pass_by_baseline_binding_criterion"] == {"trafo_loading": 8, "voltage": 6} and effect["pass_to_fail_by_criterion"] == {}
    assert (effect["scenarios_covered_baseline"], effect["scenarios_covered_with_controls_without_short_circuit"], effect["scenarios_covered_with_controls"]) == (88, 88, 88)
    assert effect["cells_failing_short_circuit_only"] == 24
    # the baseline inside the E3 run is the matrix E2 gives
    alone = e2.run(cases_root, sections_root, None, topologies=("T1",), sections=SMALL)["topologies"]["T1"]
    baseline = summary["topologies"]["T1"]["baseline_without_controls"]
    assert (alone["cells_passed"], alone["scenarios_covered"]) == (baseline["cells_passed"], baseline["scenarios_covered"]) == (266, 88)
    assert alone["failed_cells_by_binding_criterion"] == baseline["failed_cells_by_binding_criterion"]
    control = summary["topologies"]["T1"]["control"]
    assert (control["cells_with_control"], control["cells_not_at_rest"], control["cells_with_capacitors_in"], control["cells_with_taps_moved"]) == (288, 12, 164, 52)


def test_outputs_and_their_provenance(small_e3):
    out, summary = small_e3
    with open(out / "T1" / "cells.csv", encoding="utf-8", newline="") as stream:
        cells = list(csv.DictReader(stream))
    assert len(cells) == 352
    for column in ("vm_min_before_control_pu", "capacitors_in", "taps", "control_at_rest", "pcc_power_factor", "ik_max_ka", "short_circuit_margin", "short_circuit_detail",
                   "cap_step_dv_max_pu", "cap_step_dv_own_bus_max_pu", "cap_steps"):
        assert column in cells[0], column
    with open(out / "T1" / "control_effect.csv", encoding="utf-8", newline="") as stream:
        changed = list(csv.DictReader(stream))
    assert len(changed) == 14 and {r["after"] for r in changed} == {"P"}
    first = changed[0]  # an islanded mode in the grid-connected peak section: 0.931 p.u. before the controls
    assert first["scenario"] == "S001|BOTH|NONE" and first["mode"] == "T1-M03" and first["before"] == "F:voltage"
    assert float(first["vm_min_before_pu"]) < 0.97 < float(first["vm_min_after_pu"])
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
    for name in ("summary.json", "T1/matrix.csv", "T1/cells.csv", "T1/ik_max.csv", "T1/control_effect.csv", "T1/capacitor_step.csv"):
        assert (again / name).read_bytes() == (tmp_path / name).read_bytes(), name
    assert (tmp_path / "T1" / "ik_max.csv").read_bytes() == (out / "T1" / "ik_max.csv").read_bytes()  # the scan does not depend on the sections


def test_ik_max_scan_of_t1(small_e3):
    out, summary = small_e3
    scan = summary["topologies"]["T1"]["short_circuit_scan"]
    assert (scan["cases"], scan["not_allowed"], scan["failing"], scan["with_buses_not_evaluated"]) == (66, 16, 6, 4)
    assert scan["highest_ik_max_35kv_ka"] == pytest.approx(21.968, abs=1e-3) and scan["highest_ik_max_10kv_ka"] == pytest.approx(33.787, abs=1e-3)
    with open(out / "T1" / "ik_max.csv", encoding="utf-8", newline="") as stream:
        rows = {(r["event"], r["mode"]): r for r in csv.DictReader(stream)}
    # grid connected, 10 kV tie open: within the rating; tie closed, both transformers feed the fault: above it
    assert rows[("NONE", "T1-M01")]["passed"] == "1" and float(rows[("NONE", "T1-M01")]["ik_max_10kv_ka"]) == pytest.approx(21.054, abs=1e-3)
    assert rows[("NONE", "T1-M04")]["passed"] == "0" and float(rows[("NONE", "T1-M04")]["ik_max_10kv_ka"]) == pytest.approx(33.79, abs=1e-2)
    # off grid, one generator with x"d = 0.18: 28.80 kA with the 10 kV tie open, 29.79 kA with it closed (all eight converters feed in)
    assert rows[("NONE", "T1-M03")]["passed"] == "1" and float(rows[("NONE", "T1-M03")]["ik_max_10kv_ka"]) == pytest.approx(28.800, abs=1e-3)
    assert rows[("NONE", "T1-M06")]["passed"] == "1" and float(rows[("NONE", "T1-M06")]["ik_max_10kv_ka"]) == pytest.approx(29.787, abs=1e-3)


def test_short_circuit_agrees_with_pandapower_where_the_comparison_holds(cases_root, cfg_controls, kernel):
    """Grid-connected modes of T4, every converter and motor in: perunit against pandapower 3.5.6.

    Off grid the two generators can sit on one bus with different rated
    voltages (10.0 and 10.5 kV in the network file); pandapower then corrects
    both with one factor, and the two programs differ by 0.7 kA there. Each
    generator alone agrees, and perunit's sum is the sum of the two.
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

    spy = Spy.from_cases(cases_root)
    worst = 0.0
    for mode, event in (("T4-M07", "NONE"), ("T4-M10", "NONE"), ("T4-M10", "OUT_TR_MAIN_I"), ("T4-M22", "OUT_LINE_STATION_II")):
        found = sc.ik_max(network, network.initial_state(modes[mode].switches, config=cfg_controls), events[event], config=cfg_controls, kernel=spy)
        reference = captured[-1]
        pp_sc.calc_sc(reference, case="max")
        for bus, value in found.ik_ka.items():
            index = reference.tr4_metadata["ac_bus_indices"][bus]
            worst = max(worst, abs(value - float(reference.res_bus_sc.at[index, "ikss_ka"])))
        assert len(found.ik_ka) >= 10
    assert worst < 1e-9

    # the two generators on one bus, nothing else feeding: perunit gives the sum of what each gives alone,
    # 14.142 kA (rated 10.0 kV) + 13.468 kA (rated 10.5 kV)
    cfg = copy.deepcopy(cfg_controls)
    cfg["short_circuit"]["sources"].update(converters="out", motors="out", generators_island="all_in_service")
    cfg["short_circuit"]["generator_vn_kv"] = "network"
    cfg["short_circuit"]["generator_xdss_pu"] = "network"  # 0.15 p.u., as the file has it
    cfg["interlocks"]["forbid_parallel_generators"] = False
    island = network.initial_state(modes["T4-M06"].switches, config=cfg)
    both = sc.ik_max(network, island, events["NONE"], config=cfg, kernel=spy)
    assert both.ik_ka["BUS_LOAD_10_I"] == pytest.approx(14.142 + 13.468, abs=2e-3)
    # one generator per island, both rated 10.5 kV, x"d as the file has it
    cfg = copy.deepcopy(cfg_controls)
    cfg["short_circuit"]["sources"].update(converters="out", motors="out")
    cfg["short_circuit"]["generator_xdss_pu"] = "network"
    one = sc.ik_max(network, island, events["NONE"], config=cfg, kernel=spy)
    # by hand: Z = |0.0075 + j0.15| x 10.5^2 / 33.75 = 0.49061 ohm; K_G = 10 / 10.5 x 1.1 / (1 + 0.15 x 0.6) = 0.96112;
    # I"k = 1.1 x 10 / (sqrt 3 x 0.96112 x 0.49061) = 13.4685 kA, whichever of the two runs
    assert one.ik_ka["BUS_LOAD_10_I"] == pytest.approx(13.4685, abs=2e-4)
    # as configured, x"d = 0.18 p.u. on 33.75 MVA and 10.5 kV, r unchanged:
    # Z = |0.0075 + j0.18| x 10.5^2 / 33.75 = 0.58851 ohm; K_G = 10 / 10.5 x 1.1 / (1 + 0.18 x 0.6) = 0.94550;
    # I"k = 1.1 x 10 / (sqrt 3 x 0.94550 x 0.58851) = 11.4134 kA
    cfg["short_circuit"]["generator_xdss_pu"] = 0.18
    required = sc.ik_max(network, island, events["NONE"], config=cfg, kernel=spy)
    assert required.ik_ka["BUS_LOAD_10_I"] == pytest.approx(11.4134, abs=2e-4)
    assert cfg_controls["short_circuit"]["generator_xdss_pu"] == 0.18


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


def test_e3_is_the_run_with_controls(cases_root, sections_root):
    with pytest.raises(config_module.ConfigError, match="controls"):
        e3.run(cases_root, sections_root, None, config=config_module.without_controls(config_module.load()), topologies=("T1",), sections=("S001",))
