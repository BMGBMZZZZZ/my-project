"""E4 on the published inputs: cover, ranking, criteria table and motor starting of a small case."""

from __future__ import annotations

import csv

import pytest

from perunit_study import config as config_module
from perunit_study import e4, inputs
from perunit_study.model import NetworkModel

from test_e3 import small_e3  # noqa: F401  (the E3 run this stage reads)


@pytest.fixture(scope="module")
def small(small_e3, cases_root, sections_root, tmp_path_factory):  # noqa: F811
    e3_out, _ = small_e3
    out = tmp_path_factory.mktemp("e4")
    return e3_out, out, e4.run(e3_out, cases_root, sections_root, out, topologies=("T1",))


def test_the_stored_matrix_is_read_back_whole(small):
    e3_out, _, _ = small
    stored = e4.Stored(e3_out / "T1" / "matrix.csv")
    assert len(stored.scenarios) == 88 and stored.modes == [f"T1-M0{i}" for i in range(1, 7)]
    assert len(stored.passes) == 352 and sum(stored.passes.values()) == 260
    assert stored.binding[("S001|BOTH|NONE", "T1-M04")] == "short_circuit"
    assert stored.margins[("S001|BOTH|NONE", "T1-M01")] > 0


def test_small_cover_has_the_recorded_outcome(small):
    """A change here is a change of results: explain it."""
    _, _, summary = small
    t1 = summary["topologies"]["T1"]
    # framework v1.8, 8.1: with a grid, a scenario a grid-connected mode passes is not left to the off-grid mode.
    # 66 scenarios with a grid: a grid-connected mode passes in 50, only the off-grid mode in 16 (the lost PCC, the 35 kV bus faults)
    assert t1["with_grid"] == {"scenarios_with_grid": 66, "grid_connected_mode_passes": 50, "off_grid_modes_only": 16, "no_mode": 0}
    assert [m["mode"] for m in t1["modes"]] == ["T1-M01", "T1-M03", "T1-M02", "T1-M04", "T1-M05"] and t1["base_mode"] == "T1-M01"
    # from M01: M03 1 (the PCC breaker), M02 2, M04 1 (the 10 kV tie), M05 3
    assert (t1["mode_count"], t1["optimal_sets_of_this_size"], t1["switch_count"]) == (5, 2, 7)
    assert {m["mode"]: m["scenarios_covered"] for m in t1["modes"]} == {"T1-M01": 24, "T1-M03": 38, "T1-M02": 20, "T1-M04": 24, "T1-M05": 16}
    # bus faults with a grid available (36 scenarios) against the other three classes (52), confirmed 2026-12-08
    assert t1["scenarios_bus_fault_class"] == 36 and t1["coverage_bus_fault"] == 1.0 and t1["coverage_other"] == 1.0
    # a base mode per grid state; M01 serves no scenario without a grid, so nothing is switched from the off-grid base
    assert t1["base_modes"] == {"有外网": "T1-M01", "无外网": "T1-M03"} and t1["switch_count_by_grid_state"] == {"有外网": 7, "无外网": 0}
    assert t1["coverage_by_class"]["正常|无外网"]["covered"] == 2  # off grid on one generator, 10 kV tie open: within the rating
    assert t1["weighted_exposure_h"] == 0.0  # both sections are extreme ones: weight 0 (framework 5.4)
    assert summary["best_topology"] == "T1" and summary["ranking"][0]["rank"] == 1


def test_files_of_the_two_deliverables(small):
    _, out, _ = small
    read = lambda name: list(csv.DictReader(open(out / name, encoding="utf-8", newline="")))  # noqa: E731
    table = read("criteria_table.csv")
    assert {r["availability"] for r in table} == {"BOTH", "MINE_ONLY", "NEW_ONLY", "NONE"} and len({(r["availability"], r["event"]) for r in table}) == 44
    first = table[0]
    assert (first["availability"], first["event"], first["mode"], first["pcc"], first["SW_TIE_LOAD_10"], first["reason"]) == ("BOTH", "NONE", "T1-M01", "MINE", "0", "基准方式")
    none = [r for r in table if r["availability"] == "NONE" and r["event"] == "NONE"]
    assert [(r["order"], r["mode"], r["reason"]) for r in none] == [("首选", "T1-M03", "基准方式")]
    switching = read("switching.csv")
    sequences = {(r["from"], r["to"]): r["sequence"] for r in switching}
    assert sequences[("T1-M01", "T1-M03")] == "分 SW_PCC_MINE_35" and sequences[("T1-M03", "T1-M01")] == "合 SW_PCC_MINE_35"
    assert sequences[("T1-M01", "T1-M05")] == "分 SW_PCC_MINE_35 → 合 SW_PCC_NEW_35 → 合 SW_TIE_LOAD_10" and len(sequences) == 8  # from either base mode to the four others
    for name in ("criteria_table.csv", "switching.csv"):  # per topology too; for the first one they are the same files
        assert (out / "T1" / name).read_bytes() == (out / name).read_bytes()
    uncovered = read("T1/uncovered.csv")
    assert uncovered == []
    assert [r["mode"] for r in read("T1/cover.csv")] == ["T1-M01", "T1-M03", "T1-M02", "T1-M04", "T1-M05"]
    assert read("ranking.csv")[0]["topology"] == "T1"


def test_motor_start_check(small):
    _, out, summary = small
    motor = summary["topologies"]["T1"]["motor_start"]
    assert (motor["scenarios"], motor["scenarios_with_a_passing_cover_mode"]) == (12, 12)  # 2 grid-connected states x 3 grid states + 6 islanded ones
    with open(out / "T1" / "motor_start.csv", encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 2 * (6 + 4 + 4) + 6 * 2  # every mode the grid state allows
    cell = next(r for r in rows if r["scenario"] == "S001-MS-MOTOR_I|BOTH|NONE" and r["mode"] == "T1-M01")
    assert cell["passed"] == "1" and float(cell["vm_during_pu"]) == pytest.approx(0.9423, abs=1e-4) and float(cell["vm_before_pu"]) == pytest.approx(1.0005, abs=1e-4)
    assert not any("needs_transient_review" in r["detail"] for r in rows)


def test_the_decision_is_reproduced_from_the_stored_matrix_alone(small, cases_root, sections_root, tmp_path):
    e3_out, out, _ = small
    e4.run(e3_out, cases_root, sections_root, tmp_path, topologies=("T1",), with_motor_start=False)
    for name in ("ranking.csv", "criteria_table.csv", "switching.csv", "T1/cover.csv", "T1/uncovered.csv"):
        assert (tmp_path / name).read_bytes() == (out / name).read_bytes(), name


def test_off_grid_modes_can_be_left_out_where_a_grid_is_available(small, cases_root, sections_root):
    e3_out, _, summary = small
    cfg = config_module.load()
    cfg["cover"]["island_mode_when_grid_available"] = "excluded"
    other = e4.run(e3_out, cases_root, sections_root, None, config=cfg, topologies=("T1",), with_motor_start=False)["topologies"]["T1"]
    stored = e4.Stored(e3_out / "T1" / "matrix.csv", e4.cell_filter("T1", cases_root, cfg))
    assert ("S001|BOTH|NONE", "T1-M03") not in stored.passes and ("S001|NONE|NONE", "T1-M03") in stored.passes
    assert other["scenarios_covered"] <= summary["topologies"]["T1"]["scenarios_covered"]


def test_with_a_grid_a_scenario_is_covered_by_a_grid_connected_mode_where_one_passes(small, cases_root, sections_root):
    """Framework v1.8, 8.1 (confirmed 2026-12-09), held against the stored matrix cell by cell."""
    e3_out, out, summary = small
    cfg = config_module.load()
    assert cfg["cover"]["when_grid_available"] == "grid_connected_mode_where_one_passes"
    whole, kept = e4.Stored(e3_out / "T1" / "matrix.csv"), e4.Stored(e3_out / "T1" / "matrix.csv")
    counts = e4.keep_grid_connected("T1", kept, cases_root, cfg)
    assert counts == summary["topologies"]["T1"]["with_grid"]
    chosen = {m["mode"]: m["pcc"] for m in summary["topologies"]["T1"]["modes"]}
    island = [m for m in whole.modes if m == "T1-M03" or m == "T1-M06"]
    assert {chosen[m] for m in island if m in chosen} == {"ISLAND"}
    connected = [m for m in whole.modes if m not in island]
    for row in whole.rows:
        s = row["scenario"]
        some = any(whole.passes.get((s, m)) for m in connected)
        if row["availability"] == "NONE" or not some:
            assert all(kept.passes.get((s, m)) == whole.passes.get((s, m)) for m in whole.modes)  # nothing taken out
            continue
        assert all((s, m) not in kept.passes and (s, m) not in kept.margins for m in island)
        # ... and the cover holds a grid-connected mode that passes there
        assert any(whole.passes.get((s, m)) for m in chosen if chosen[m] != "ISLAND"), s
    # the table sends no scenario with a grid to the off-grid mode unless no grid-connected mode of the matrix passes
    with open(out / "criteria_table.csv", encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["pcc"] == "ISLAND" and row["availability"] != "NONE":
                sections = [x["section"] for x in whole.rows if (x["availability"], x["event"]) == (row["availability"], row["event"])] if row["section_ids"] == "全部" else row["section_ids"].split(";")
                for section in sections:
                    assert not any(whole.passes.get((f"{section}|{row['availability']}|{row['event']}", m)) for m in connected)


def test_without_the_rule_the_cover_is_the_one_of_version_1_7(small, cases_root, sections_root):
    e3_out, _, _ = small
    cfg = config_module.load()
    cfg["cover"]["when_grid_available"] = "any_passing_mode"
    t1 = e4.run(e3_out, cases_root, sections_root, None, config=cfg, topologies=("T1",), with_motor_start=False)["topologies"]["T1"]
    # the off-grid mode serves every scenario of these two sections; the grid-connected base mode comes on top of it
    assert [m["mode"] for m in t1["modes"]] == ["T1-M01", "T1-M03"] and (t1["mode_count"], t1["optimal_sets_of_this_size"], t1["switch_count"]) == (2, 4, 1)
    assert t1["with_grid"] == {"scenarios_with_grid": 0, "grid_connected_mode_passes": 0, "off_grid_modes_only": 0, "no_mode": 0}
    cfg["cover"]["when_grid_available"] = "sometimes"
    with pytest.raises(config_module.ConfigError):
        config_module.check(cfg)


def test_the_criteria_table_names_grid_connected_modes_first(small, cases_root):
    """Confirmed 2026-12-08: with a grid, an off-grid mode only takes the sections no grid-connected mode covers."""
    e3_out, out, summary = small
    result = summary["topologies"]["T1"]
    stored = e4.Stored(e3_out / "T1" / "matrix.csv")
    cfg = config_module.load()
    assert cfg["cover"]["criteria_table_order"] == "grid_connected_first"
    table = e4.criteria_table("T1", stored, result, cases_root, cfg)
    pcc = {m["mode"]: m["pcc"] for m in result["modes"]}
    for row in table:
        if row["mode"] and row["pcc"] == "ISLAND" and row["availability"] != "NONE":
            sections = set(row["section_ids"].split(";")) if row["section_ids"] != "全部" else None
            for mode in (m for m in pcc if pcc[m] != "ISLAND"):
                covered = {s.split("|")[0] for s in stored.scenarios if stored.passes.get((s, mode)) and s.split("|")[1:] == [row["availability"], row["event"]]}
                assert not covered if sections is None else not covered & sections
    # the other order lets the mode that covers most sections come first, whatever its PCC state
    cfg["cover"]["criteria_table_order"] = "most_sections_first"
    other = e4.criteria_table("T1", stored, result, cases_root, cfg)
    assert {(r["availability"], r["event"]) for r in other} == {(r["availability"], r["event"]) for r in table}


def test_grid_connected_first_by_a_made_up_matrix():
    """Two sections, one grid state; the off-grid mode covers both, the grid-connected one covers one."""
    from perunit_study.cover import greedy_assignment

    passes = {("a", "GRID"): True, ("a", "OFF"): True, ("b", "OFF"): True}
    assert greedy_assignment(["a", "b"], ["GRID", "OFF"], passes) == [("OFF", ["a", "b"])]  # most sections first
    first = greedy_assignment(["a", "b"], ["GRID"], passes)
    rest = greedy_assignment([s for s in ["a", "b"] if not any(s in c for _, c in first)], ["OFF"], passes)
    assert first + rest == [("GRID", ["a"]), ("OFF", ["b"])]  # what criteria_table does with grid_connected_first


def test_ranking_orders_by_the_seven_levels():
    def result(fault, other, modes, switches, kept, margin, supplied=0.5):
        return {"coverage_bus_fault": fault, "coverage_other": other, "uninterrupted_load": supplied, "mode_count": modes, "switch_count": switches, "retained_source_capacity": kept, "margin": margin, "weighted_exposure_h": 0.0}

    ranking = e4.rank({
        "A": result(0.9, 1.0, 2, 1, 1.0, 0.5), "B": result(1.0, 0.8, 5, 9, 0.8, 0.0), "C": result(1.0, 0.8, 4, 9, 0.8, 0.0),
        "D": result(1.0, 0.8, 4, 7, 0.8, 0.0), "E": result(1.0, 0.8, 4, 7, 0.8, 0.1), "F": result(1.0, 0.9, 9, 9, 0.8, 0.0),
        "G": result(1.0, 0.8, 4, 7, 0.9, 0.0),  # keeps more of the sources than D and E: before both, whatever the margin
        "H": result(1.0, 0.8, 9, 9, 0.1, 0.0, supplied=0.6),  # keeps more of the load supplied: before all of the same coverage, whatever the modes
    })
    assert [r["topology"] for r in ranking] == ["F", "H", "G", "E", "D", "C", "B", "A"]
    assert [r["separated_from_previous_by"] for r in ranking] == ["", "其余场景覆盖率", "不间断供电负荷比例", "事故后保留电源容量", "裕度", "切换开关数", "方式数", "母线故障类覆盖率"]
    assert ranking[1]["uninterrupted_load"] == 0.6
    # without the share, the six levels of before: a result that has none ties on that level
    six = e4.rank({name: {**r, "uninterrupted_load": None} for name, r in {"D": result(1.0, 0.8, 4, 7, 0.8, 0.0, 0.9), "G": result(1.0, 0.8, 4, 7, 0.9, 0.0, 0.1)}.items()})
    assert [r["topology"] for r in six] == ["G", "D"]


def test_the_load_supplied_without_a_break_sees_the_sections_of_the_load_station(cases_root, sections_root, cfg):
    """A fault of a 35 kV bus of the load station, off grid. T2 has one such bus: all of the load waits for the generators.

    T4 has two: the section that is left keeps its half. A fault at the new-energy station leaves the load
    supplied in both, and with everything in service nothing is interrupted.
    """
    dispatch = {s.id: s.dispatch_mw for s in inputs.read_sections(sections_root / inputs.SECTIONS_FILE)}
    found = {}
    for topology, mode_id in (("T2", "T2-M03"), ("T4", "T4-M09")):
        base = cases_root / inputs.TOPOLOGY_DIR / topology
        network = NetworkModel(inputs.read_json(base / "network.json"), cfg)
        mode = next(m for m in inputs.read_modes(base / "modes.csv", network.pcc_switches) if m.id == mode_id)
        events = {e.id: e for e in inputs.read_events(base / "n1.csv")}
        for event in ("BUSFAULT_BUS_LOAD_35_I", "BUSFAULT_BUS_NEW_35_I"):
            row = {"scenario": "x", "section": "S001", "event": event}
            found[topology, event] = e4.uninterrupted_load(network, [mode], events, [row], {("x", mode_id): True}, dispatch, cfg)
        assert e4.uninterrupted_load(network, [mode], events, [row], {}, dispatch, cfg) is None  # no mode of the cover passes: no value
    assert found["T2", "BUSFAULT_BUS_LOAD_35_I"] < 0.05 and 0.45 < found["T4", "BUSFAULT_BUS_LOAD_35_I"] < 0.55
    assert found["T2", "BUSFAULT_BUS_NEW_35_I"] == found["T4", "BUSFAULT_BUS_NEW_35_I"] == 1.0


def test_retained_source_capacity_is_the_share_of_the_ratings_left_on_live_buses(cases_root, cfg):
    # T3 has one new-energy 35 kV bus: its fault takes PV A-D and BESS A-D, and the two generators are what is left.
    # T4 loses one section: half of the PV and of the storage stays.
    kinds = cfg["cover"]["retained_source_capacity"]["kinds"]
    for topology, mode_id in (("T3", "T3-M12"), ("T4", "T4-M24")):
        base = cases_root / inputs.TOPOLOGY_DIR / topology
        network = NetworkModel(inputs.read_json(base / "network.json"), cfg)
        mode = next(m for m in inputs.read_modes(base / "modes.csv", network.pcc_switches) if m.id == mode_id)
        events = {e.id: e for e in inputs.read_events(base / "n1.csv")}
        sources = network.of_kind(*kinds)
        total = sum(e.sn_mva for e in sources)
        generators = sum(e.sn_mva for e in sources if e.kind == "generator")
        one = lambda event: e4.retained_source_capacity(network, [mode], events, [{"scenario": "s", "event": event}], {("s", mode_id): True}, cfg)
        assert one("OUT_LINE_STATION_I") == pytest.approx(1.0)
        expected = generators / total if topology == "T3" else (generators + (total - generators) / 2) / total
        assert one("BUSFAULT_BUS_NEW_35_I") == pytest.approx(expected, abs=1e-12), topology
    assert e4.retained_source_capacity(network, [mode], events, [], {}, cfg) is None


def test_start_states_and_weights_are_read(sections_root):
    starts = inputs.read_start_sections(sections_root / inputs.START_SECTIONS_FILE)
    assert len(starts) == 8 and starts[0][1] == "MOTOR_I" and starts[0][0].dispatch_mw["MOTOR_I"] == 0.0  # 4.4: eight states
    assert "base_section" not in starts[0][0].dispatch_mw
    weights = inputs.read_weights(sections_root / inputs.WEIGHTS_FILE)
    assert len(weights) == 42 and weights["S001"] == 0.0 and sum(weights.values()) == pytest.approx(17520.0)
