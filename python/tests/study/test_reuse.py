"""R1 to R5: each with a small case that can be worked by hand."""

from __future__ import annotations

import math

import pytest

from perunit_study import config as config_module
from perunit_study import reuse
from perunit_study.inputs import TOPOLOGY_DIR, read_modes, read_network
from perunit_study.model import NetworkModel


def network() -> dict:
    """Two buses, a double cable and a 25 MVA transformer; a load and a bus coupler without a rated current."""
    return {
        "buses": [{"id": "B35", "kind": "ac", "vn_kv": 35.0}, {"id": "B10", "kind": "ac", "vn_kv": 10.0}, {"id": "B10B", "kind": "ac", "vn_kv": 10.0}],
        "lines": [{"id": "L1", "from_bus": "B35", "to_bus": "B35", "max_i_ka": 0.4, "parallel": 2}],
        "transformers": [{"id": "TR", "hv_bus": "B35", "lv_bus": "B10", "sn_mva": 25.0, "vn_hv_kv": 35.0, "vn_lv_kv": 10.0}],
        "loads": [{"id": "LD", "bus": "B10"}],
        "switches": [
            {"id": "SW_L1", "kind": "element", "bus": "B35", "element_id": "L1"},
            {"id": "SW_TR_LV", "kind": "element", "bus": "B10", "element_id": "TR"},
            {"id": "SW_LD", "kind": "element", "bus": "B10", "element_id": "LD"},
            {"id": "SW_TIE", "kind": "bus_bus", "bus": "B10", "other_bus": "B10B"},
        ],
    }


def cell(scenario, mode, pcc, passed, line, trafo, vmin, vmax, event="NONE", line_name="L1", trafo_name="TR"):
    return {"scenario": scenario, "mode": mode, "pcc": pcc, "event": event, "passed": str(int(passed)), "vm_min_pu": str(vmin), "vm_max_pu": str(vmax),
            "line_loading_max_percent": str(line), "trafo_loading_max_percent": str(trafo),
            "line_loading_detail": f"{line_name} {line:.1f}%", "trafo_loading_detail": f"{trafo_name} {trafo:.1f}%"}


CELLS = [
    cell("S1", "M1", "MINE", True, 50.0, 80.0, 0.98, 1.02),
    cell("S2", "M1", "MINE", True, 30.0, 40.0, 0.97, 1.01, trafo_name="TR_BOX"),
    cell("S1", "M2", "ISLAND", True, 60.0, 20.0, 0.99, 1.03),
    cell("S2", "M2", "ISLAND", False, 99.0, 99.0, 0.50, 1.50),  # fails: not in the envelope
]
IK_MAX = {("NONE", "M1"): {"ik_max_35kv_ka": "20.0", "ik_max_10kv_ka": "28.0"}, ("NONE", "M2"): {"ik_max_35kv_ka": "4.0", "ik_max_10kv_ka": "18.0"}}
IK_MIN = {
    ("NONE", "M1"): {"allowed": "1", "ik_min_sources_35kv_ka": "9.0", "ik_min_sources_10kv_ka": "12.0", "converter_sum_35kv_ka": "4.5", "converter_sum_10kv_ka": "15.8"},
    ("NONE", "M2"): {"allowed": "1", "ik_min_sources_35kv_ka": "", "ik_min_sources_10kv_ka": "2.0", "converter_sum_35kv_ka": "2.2", "converter_sum_10kv_ka": "7.9"},
}


def test_objects_are_the_switches_with_the_rated_current_of_what_they_connect():
    found = {o["object"]: o for o in reuse.objects(network())}
    assert found["SW_L1"]["rated_ka"] == pytest.approx(0.8)  # 0.4 kA x 2 systems
    assert found["SW_TR_LV"]["rated_ka"] == pytest.approx(25.0 / (math.sqrt(3.0) * 10.0))  # 1.4434 kA at the 10 kV side
    assert found["SW_LD"]["rated_ka"] is None and found["SW_TIE"]["kind"] == "coupler" and found["SW_TIE"]["level_kv"] == 10.0


def test_r1_envelope_of_the_passing_cells_with_the_cell_of_every_extreme():
    rows = {(r["scope"], r["object"]): r for r in reuse.envelope(reuse.objects(network()), CELLS, IK_MAX, IK_MIN, ["M1"])}
    line = rows[("all_passing", "SW_L1")]
    assert line["cells"] == 3
    assert line["i_load_max_ka"] == pytest.approx(0.48) and line["i_load_max_cell"] == "S1@M2"  # 60 % of 0.8 kA
    assert line["ik_max_ka"] == 20.0 and line["ik_max_cell"] == "S1@M1"
    assert line["ik_min_grid_ka"] == 9.0 and line["ik_min_grid_converter_sum_ka"] == 4.5
    assert line["ik_min_island_ka"] is None and line["ik_min_island_cells_without_value"] == 1  # 35 kV off grid: no voltage-fed source
    assert (line["vm_min_pu"], line["vm_min_cell"], line["vm_max_pu"], line["vm_max_cell"]) == (0.97, "S2@M1", 1.03, "S1@M2")  # the failing 0.50 and 1.50 are out
    trafo = rows[("all_passing", "SW_TR_LV")]
    assert trafo["i_load_max_ka"] == pytest.approx(0.8 * 25.0 / (math.sqrt(3.0) * 10.0))  # 80 %
    assert trafo["i_load_as_worst_element_ka"] == pytest.approx(0.8 * 1.443376, rel=1e-6) and trafo["i_load_as_worst_element_cell"] == "S1@M1"
    assert trafo["ik_min_island_ka"] == 2.0 and trafo["ik_min_grid_ka"] == 12.0 and trafo["ik_max_ka"] == 28.0
    assert rows[("all_passing", "SW_LD")]["i_load_max_ka"] is None and rows[("all_passing", "SW_LD")]["i_load_max_basis"] == reuse.NO_LOAD_CURRENT
    cover = rows[("cover_modes", "SW_L1")]  # mode M1 only
    assert cover["cells"] == 2 and cover["i_load_max_ka"] == pytest.approx(0.40) and cover["vm_max_pu"] == 1.02 and cover["ik_min_island_ka"] is None


def test_r1_reads_the_loading_of_a_main_transformer_judged_after_an_event():
    assert reuse._named("TR_MAIN_II 101.7% of 130%") == ("TR_MAIN_II", 101.7) and reuse._named("LINE_STATION_I 28.1%") == ("LINE_STATION_I", 28.1)
    assert reuse._named("(no solution)") == ("(no", None) and reuse._named("") == ("", None)


def test_r2_counts_the_failing_cells_by_what_binds_them():
    def failing(binding, detail, event, availability):
        return {"passed": "0", "binding": binding, f"{binding}_detail": detail, "event": event, "availability": availability}
    cells = [
        failing("short_circuit", "BUS_A 33.79 kA; converter-fed, by upper bound: 5 buses", "NONE", "BOTH"),
        failing("short_circuit", "BUS_A 32.10 kA", "NONE", "BOTH"),
        failing("source_capacity", "BESS_A 112.0%", "OUT_X", "NONE"),
        failing("capacitor_step", "CAP_NEW_II:in@BUS_PV_C_HV +0.0402 p.u.", "NONE", "BOTH"),
        failing("interlock", "SPLIT_WHEN_GRID_CONNECTED", "OUT_X", "BOTH"),
        {"passed": "1", "binding": "", "event": "NONE", "availability": "BOTH"},
    ]
    found = reuse.attribution(cells, {"NONE": "正常", "OUT_X": "元件N-1"}, top=2)
    assert found["failing_cells"] == 5 and found["by_criterion"]["short_circuit"] == 2
    assert found["top"][0] == {"rank": 1, "criterion": "short_circuit", "device": "BUS_A", "event_class": "正常", "availability": "BOTH", "cells": 2, "share": 0.4}
    assert len(found["top"]) == 2 and found["top"][1]["cells"] == 1
    assert reuse.device_of("capacitor_step", "CAP_NEW_II:in@BUS_PV_C_HV +0.0402 p.u.") == "CAP_NEW_II"
    assert reuse.device_of("voltage", "normal: BUS_LOAD_35_II 0.9993 p.u.") == "BUS_LOAD_35_II" and reuse.device_of("pcc_power_factor", "P +0.081 MW") == "PCC"


def test_r2_cells_a_change_wins_back_and_loses():
    base = {"a": False, "b": False, "c": True, "d": True}
    assert reuse.won_back(base, {"a": True, "b": False, "c": False, "d": True}) == {"cells_won_back": 1, "cells_lost": 1}


def test_r3_ratio_of_the_lowest_fault_current_to_the_highest_load_current():
    assert reuse.screen(3.0, 1.5, 1.5) == (2.0, reuse.VIABLE)
    assert reuse.screen(2.0, 1.6, 1.5) == (1.25, reuse.NOT_VIABLE)
    assert reuse.screen(2.25, 1.5, 1.5) == (1.5, reuse.VIABLE)  # at the threshold: not below it
    assert reuse.screen(None, 1.6, 1.5) == (None, reuse.NO_DATA)  # no estimate in its place
    assert reuse.screen(2.0, None, 1.5) == (None, reuse.NO_LOAD_CURRENT)


def test_r3_per_object_and_mode_on_grid_and_off():
    rows = {(r["mode"], r["object"]): r for r in reuse.protection_screen(reuse.objects(network()), CELLS, IK_MIN, {"M1": "MINE", "M2": "ISLAND"}, 1.5)}
    on = rows[("M1", "SW_TR_LV")]  # 12 kA over 80 % of 1.4434 kA
    assert on["grid_state"] == "并网" and on["ratio"] == pytest.approx(12.0 / (0.8 * 1.443376), rel=1e-6) and on["flag"] == reuse.VIABLE
    off = rows[("M2", "SW_TR_LV")]  # 2.0 kA over 20 % of 1.4434 kA = 6.93
    assert off["grid_state"] == "离网" and off["ratio"] == pytest.approx(2.0 / (0.2 * 1.443376), rel=1e-6)
    assert rows[("M2", "SW_L1")]["flag"] == reuse.NO_DATA and rows[("M2", "SW_L1")]["events_without_ik_min"] == 1  # 35 kV off grid has converters only
    assert rows[("M1", "SW_LD")]["flag"] == reuse.NO_LOAD_CURRENT
    low = reuse.protection_screen(reuse.objects(network()), CELLS, IK_MIN, {"M1": "MINE", "M2": "ISLAND"}, 10.0)
    assert {r["object"] for r in low if r["flag"] == reuse.NOT_VIABLE} == {"SW_TR_LV"}  # 6.93 off grid is below 10; 10.39 on grid is not


def test_r4_the_fewest_operations_with_every_state_between_legal():
    one_at_most = lambda s: not (s["A"] and s["B"])  # noqa: E731
    # A closed -> B closed: closing B first would have both closed, so A opens first
    assert reuse.shortest_sequence({"A": True, "B": False}, {"A": False, "B": True}, one_at_most) == [("A", False), ("B", True)]
    # the other state between is forbidden too: no path
    exactly_one = lambda s: s["A"] != s["B"]  # noqa: E731
    assert reuse.shortest_sequence({"A": True, "B": False}, {"A": False, "B": True}, exactly_one) is None
    # a detour: C has to close before A may open, and open again at the end is not asked for
    needs_c = lambda s: s["A"] or s["C"]  # noqa: E731
    assert reuse.shortest_sequence({"A": True, "B": False, "C": False}, {"A": False, "B": True, "C": True}, needs_c) == [("B", True), ("C", True), ("A", False)]
    assert reuse.shortest_sequence({"A": True}, {"A": True}, lambda s: False) == []


def test_r4_graph_of_the_cover_of_t4(cases_root):
    config = config_module.load()
    base = cases_root / TOPOLOGY_DIR / "T4"
    model = NetworkModel(read_network(base / "network.json", config), config)
    modes = {m.id: m for m in read_modes(base / "modes.csv", model.pcc_switches)}
    graph = reuse.transition_graph(model, [modes[m] for m in ("T4-M19", "T4-M24", "T4-M20")], config)
    nodes = {n["mode"]: n for n in graph["nodes"]}
    assert nodes["T4-M19"]["SW_ZIG_I"] == 0 and nodes["T4-M24"]["SW_ZIG_I"] == 1 and nodes["T4-M24"]["SW_ZIG_II"] == 0  # earthing: none on grid, one per island off grid
    edges = {(e["from"], e["to"]): e for e in graph["edges"]}
    assert len(edges) == 6 and all(e["steps"] == e["switches_that_differ"] for e in edges.values())
    # from one grid to the other: the two PCC breakers are never closed together
    assert edges[("T4-M19", "T4-M20")]["sequence"] == "分 SW_PCC_MINE_35 → 合 SW_PCC_NEW_35"
    assert edges[("T4-M19", "T4-M24")]["which"] == "SW_PCC_MINE_35;SW_TIE_LOAD_10;SW_ZIG_I"  # the earthing breaker counts
    assert "<svg" in reuse.draw(graph) and reuse.draw(graph).count("<circle") == 3


def test_r5_losses_times_hours_by_year():
    config = {"scenario": {"island_states": ["I"], "island_availability": ["NONE"], "grid_connected_states": ["G"]}}
    sections = [
        {"section_id": "S1", "group": "Y1", "state": "G", "weight_h": "6000"},
        {"section_id": "S2", "group": "Y1", "state": "G", "weight_h": "2760"},
        {"section_id": "S3", "group": "Y1", "state": "I", "weight_h": "0"},  # an extreme section: no hours
        {"section_id": "S4", "group": "Y2", "state": "G", "weight_h": "8760"},
    ]
    table = [
        {"availability": "BOTH", "event": "NONE", "mode": "M1", "section_ids": "S1;S4"},
        {"availability": "BOTH", "event": "NONE", "mode": "M2", "section_ids": "S2"},
        {"availability": "BOTH", "event": "OUT_X", "mode": "M9", "section_ids": "全部"},
        {"availability": "NONE", "event": "NONE", "mode": "M3", "section_ids": "全部"},
    ]
    cells = {
        ("S1|BOTH|NONE", "M1"): {"passed": "1", "loss_mw": "0.1"}, ("S2|BOTH|NONE", "M2"): {"passed": "1", "loss_mw": "0.2"},
        ("S2|BOTH|NONE", "M1"): {"passed": "1", "loss_mw": "9.9"},  # not the mode of the table
        ("S3|NONE|NONE", "M3"): {"passed": "1", "loss_mw": "0.5"}, ("S4|BOTH|NONE", "M1"): {"passed": "0", "loss_mw": "0.3"},
    }
    found = reuse.annual_losses(sections, table, cells, config, "BOTH")
    assert found["by_group"]["Y1"]["loss_mwh"] == pytest.approx(0.1 * 6000 + 0.2 * 2760)  # 600 + 552 = 1152 MWh
    assert found["by_group"]["Y1"]["hours"] == 8760.0
    assert found["by_group"]["Y2"]["loss_mwh"] == 0 and found["weighted_sections_without_a_loss"] == ["S4"]  # a failing cell is not counted, and is said
    assert reuse.mode_of(table, "NONE", "S3") == "M3" and reuse.mode_of(table, "MINE_ONLY", "S1") is None


def test_the_values_of_r_come_from_the_configuration():
    config = config_module.load()
    assert config["reuse"]["r3"]["min_ratio"] == 1.5 and config["reuse"]["r3"]["enters_the_matrix"] is False and config["reuse"]["r5"]["enters_the_ranking"] is False
    broken = config_module.load()
    broken["reuse"]["r3"]["min_ratio"] = 0
    with pytest.raises(config_module.ConfigError):
        config_module.check(broken)
