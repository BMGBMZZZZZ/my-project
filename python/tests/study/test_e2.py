"""E2 on the published inputs: a small survival matrix, and the checks behind it."""

from __future__ import annotations

import csv
import math

import pytest

import mini
from perunit_study import e2, inputs
from perunit_study.kernel import Kernel
from perunit_study.model import NetworkModel
from perunit_study.solve import solve
from perunit_study.topology import NO_EVENT, analyse

SMALL = ("S001", "S004", "S005")  # grid connected at peak load; islanded on the generator; islanded by day


@pytest.fixture(scope="module")
def small(cases_root, sections_root, tmp_path_factory):
    out = tmp_path_factory.mktemp("e2")
    return out, e2.run(cases_root, sections_root, out, topologies=("T1",), sections=SMALL)


def test_small_matrix_has_the_recorded_outcome(small):
    """3 sections x 4 grid states x 11 events on T1. A change here is a change of results: explain it."""
    _, summary = small
    t1 = summary["topologies"]["T1"]
    assert (t1["scenarios"], t1["modes"], t1["cells"]) == (132, 6, 528)  # 3 * (6 + 4 + 4 + 2) * 11 cells
    # 2026-12-08: after a contingency the main transformers are judged against 130 % (it was 360 cells and 119 scenarios at 100 %)
    assert (t1["cells_passed"], t1["scenarios_covered"], t1["scenarios_mismatched"]) == (384, 121, 77)
    assert t1["failed_cells_by_binding_criterion"] == {"interlock": 96, "source_capacity": 40, "voltage": 8}
    assert t1["cells_failing_grounding"] == 0
    assert "power_flow" not in t1["failed_cells_by_criterion"]  # every case converged


def test_outputs_carry_every_cell_and_their_provenance(small):
    out, summary = small
    with open(out / "T1" / "matrix.csv", encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 132
    first = rows[0]
    assert first["scenario"] == "S001|BOTH|NONE" and first["dispatch"] == e2.MATCH
    assert first["T1-M01"].startswith("P|") and first["T1-M03"].startswith("F:voltage|-")  # pass or the binding criterion, then the margin
    none = next(r for r in rows if r["scenario"] == "S001|NONE|NONE")
    assert none["dispatch"] == e2.MISMATCH and none["T1-M01"] == "" and none["T1-M03"].startswith("P|")  # grid modes are not allowed without a grid
    with open(out / "T1" / "cells.csv", encoding="utf-8", newline="") as stream:
        assert sum(1 for _ in stream) == 528 + 1
    assert set(summary["inputs"]) == {"cases", "sections"}
    assert "projects/tr4/out/tr4_element_P.csv" in summary["inputs"]["sections"]["files"]
    assert summary["config"]["values"]["voltage"]["normal"]["35"] == {"upper": 0.07, "lower": -0.03}
    assert summary["versions"]["pandapower"] == "3.5.6"


def test_a_second_run_writes_the_same_bytes(small, cases_root, sections_root, tmp_path):
    out, _ = small
    e2.run(cases_root, sections_root, tmp_path, topologies=("T1",), sections=SMALL)
    for name in ("summary.json", "T1/matrix.csv", "T1/cells.csv"):
        assert (tmp_path / name).read_bytes() == (out / name).read_bytes(), name


@pytest.mark.parametrize("topology", inputs.TOPOLOGIES)
def test_interlocks_agree_with_the_published_mode_tables(cases_root, cfg, topology):
    """Before any contingency the interlocks give what modes.csv says, combination by combination."""
    base = cases_root / inputs.TOPOLOGY_DIR / topology
    network = NetworkModel(inputs.read_json(base / "network.json"), cfg)
    with open(base / "modes.csv", encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert (len(rows), sum(r["legal"] == "1" for r in rows)) == {"T1": (6, 6), "T2": (12, 12), "T3": (12, 9), "T4": (24, 19)}[topology]
    for row in rows:
        switches = {k: v == "1" for k, v in row.items() if k.startswith("SW_")}
        switches.update({sid: name == row["pcc"] for name, sid in network.pcc_switches.items()})
        topo = analyse(network, network.initial_state(switches, config=cfg).switches, {}, NO_EVENT, cfg)
        assert topo.violations == sorted(v for v in row["violations"].split(";") if v), row["mode_id"]
        assert (not topo.violations) == (row["legal"] == "1"), row["mode_id"]
        if row["pcc"] == "ISLAND":
            assert len(topo.islands) == int(row["n_islands"]), row["mode_id"]


def test_a_station_line_outage_lets_t4_close_both_ties_and_stay_on_the_grid(cases_root, sections_root, cfg, kernel):
    """Decided 2026-12-07: a mode is judged on the network after the event, not on the list of modes legal before it.

    Shown with the station-ring rule switched on, as it was until 2026-12-08: both 35 kV ties closed was forbidden
    with both lines in service and allowed with one out. The mode table now calls those modes legal (19 of 24).
    """
    ring = ("T4-M19", "T4-M20", "T4-M22", "T4-M23")
    base = cases_root / inputs.TOPOLOGY_DIR / "T4"
    network = NetworkModel(inputs.read_json(base / "network.json"), cfg)
    modes = inputs.read_modes(base / "modes.csv", network.pcc_switches)
    assert (len(modes), sum(m.legal_before_contingency for m in modes)) == (24, 19)
    none = inputs.Scenario(next(s for s in inputs.read_sections(sections_root / inputs.SECTIONS_FILE) if s.id == "S001"), "BOTH", inputs.read_events(base / "n1.csv")[0])
    assert none.event.id == "NONE" and all(e2.make_judge(network, kernel, cfg)(none, m).binding != "interlock" for m in modes if m.id in ring)
    cfg["interlocks"]["forbid_station_ring_via_both_ties"] = True
    events = {e.id: e for e in inputs.read_events(base / "n1.csv")}
    section = next(s for s in inputs.read_sections(sections_root / inputs.SECTIONS_FILE) if s.id == "S001")
    judge = e2.make_judge(network, kernel, cfg)
    grid = [m for m in modes if m.pcc != "ISLAND"]
    for event in ("OUT_LINE_STATION_I", "OUT_LINE_STATION_II"):
        scenario = inputs.Scenario(section, "BOTH", events[event])
        cells = {m.id: judge(scenario, m) for m in grid}
        # none of the modes that are legal with both lines in service keeps the station in one piece ...
        assert all(cells[m.id].binding == "interlock" for m in grid if m.legal_before_contingency and m.id not in ring)
        # ... both 35 kV ties closed does (M19, M20, M22, M23), and passes
        assert all(cells[i].passed for i in ring), event
        # the tie pattern that is a ring across 35 and 10 kV while both lines carry (M16, M17) is no ring
        # with one line out, but M16 with line I out would carry the exchange between the grid at load
        # 35 I and the new-energy station through the 10 kV tie, which is forbidden
        transfer = {"T4-M16"} if event == "OUT_LINE_STATION_I" else set()
        assert {i for i in ("T4-M16", "T4-M17") if "interlock" in cells[i].failed} == transfer, event
        assert all("TRANSFER_35_VIA_10_TIE" in cells[i].verdicts[0].detail for i in transfer)
    # with both lines in service the same modes are the ring the rule forbids
    assert all(judge(none, m).binding == "interlock" for m in grid if m.id in ring)


def test_the_two_examples_of_the_topology_readme(cases_root, cfg):
    """README v1.6, 11.3: T4-M04 with main transformer I out splits; T4-M03 with new-energy bus I faulted leaves a generator-only part."""
    base = cases_root / inputs.TOPOLOGY_DIR / "T4"
    network = NetworkModel(inputs.read_json(base / "network.json"), cfg)
    modes = {m.id: m for m in inputs.read_modes(base / "modes.csv", network.pcc_switches)}
    events = {e.id: e for e in inputs.read_events(base / "n1.csv")}
    run = lambda mode, event: analyse(network, network.initial_state(modes[mode].switches, config=cfg).switches, {}, events[event], cfg)
    assert run("T4-M04", "OUT_TR_MAIN_I").violations == ["SPLIT_WHEN_GRID_CONNECTED"]
    topo = run("T4-M03", "BUSFAULT_BUS_NEW_35_I")
    assert sorted(i.reference for i in topo.islands if i.energized) == [("bess", "BESS_C"), ("generator", "GEN_A")]
    assert topo.separated == ["TR_MAIN_I"] and topo.intentionally_dead == {"BUS_LOAD_35_I"}


def test_rewritten_network_equals_a_freshly_built_one(cases_root, sections_root, cfg, kernel):
    """The cache writes scenarios into a built network; the builder itself has to give the same."""
    fresh = Kernel.from_cases(cases_root, cache=False)
    base = cases_root / inputs.TOPOLOGY_DIR / "T4"
    network = NetworkModel(inputs.read_json(base / "network.json"), cfg)
    modes = {m.id: m for m in inputs.read_modes(base / "modes.csv", network.pcc_switches)}
    events = {e.id: e for e in inputs.read_events(base / "n1.csv")}
    sections = {s.id: s for s in inputs.read_sections(sections_root / inputs.SECTIONS_FILE)}
    sample = [
        ("S001", "T4-M07", "NONE"), ("S002", "T4-M10", "OUT_TR_MAIN_II"), ("S004", "T4-M03", "NONE"),
        ("S004", "T4-M06", "BUSFAULT_BUS_NEW_35_I"), ("S005", "T4-M03", "BUSFAULT_BUS_NEW_35_II"), ("S003", "T4-M12", "BUSFAULT_BUS_LOAD_10_I"),
        ("S001", "T4-M11", "OUT_TR_MAIN_I"),  # a cell that follows others in the same cached network
    ]
    compared = 0
    for section, mode, event in sample:
        state = network.initial_state(modes[mode].switches, config=cfg)
        a, state_a = solve(network, state, sections[section].dispatch_mw, events[event], config=cfg, kernel=kernel)
        b, state_b = solve(network, state, sections[section].dispatch_mw, events[event], config=cfg, kernel=fresh)
        assert state_a == state_b and a.converged and b.converged, (section, mode, event)
        for field in ("bus_vm_pu", "line_loading_percent", "trafo_loading_percent"):
            x, y = getattr(a, field), getattr(b, field)
            assert x.keys() == y.keys(), (section, mode, event, field)
            assert all(abs(x[k] - y[k]) <= 1e-9 for k in x), (section, mode, event, field)
        assert a.source_pq.keys() == b.source_pq.keys()
        assert all(math.dist(a.source_pq[k], b.source_pq[k]) <= 1e-7 for k in a.source_pq)
        compared += len(a.bus_vm_pu)
    assert compared > 100


def test_one_transformer_one_load_by_hand(cfg, kernel):
    """A slack at 1.0 p.u., one 35/10 kV transformer, one load: the voltage has a closed form.

    Per unit on 100 MVA: z = (0.5 % + j sqrt(7.5^2 - 0.5^2) %) * 100 / 25, S = 0.10 + j0.04.
    With u = V^2: u^2 + (2 (P r + Q x) - 1) u + |S|^2 |z|^2 = 0.
    """
    network = NetworkModel(mini.mini_model(), cfg)
    ties = {"SW_TIE_NEW_35": True, "SW_TIE_LOAD_35": False, "SW_TIE_LOAD_10": False}
    state = network.initial_state({**ties, **mini.MINE}, config=cfg)
    result, _ = solve(network, state, {"LOAD_I_IMPORTANT": -10.0}, config=cfg, kernel=kernel)

    r, x = 0.5 / 100 * 4, math.sqrt(7.5**2 - 0.5**2) / 100 * 4
    p, q = 0.10, 0.04
    a = 1 - 2 * (p * r + q * x)
    v = math.sqrt((a + math.sqrt(a * a - 4 * (p * p + q * q) * (r * r + x * x))) / 2)
    assert v == pytest.approx(0.985382, abs=1e-6)  # the number worked out on paper
    assert result.converged and result.bus_vm_pu["BUS_LOAD_10_I"] == pytest.approx(v, abs=1e-9)
    assert result.bus_vm_pu["BUS_LOAD_35_I"] == pytest.approx(1.0, abs=1e-12)
    current = math.hypot(p, q) / v  # p.u. on 100 MVA; the transformer is rated 25 MVA
    assert result.trafo_loading_percent["TR_MAIN_I"] == pytest.approx(100 * current * 4, abs=1e-6)
    assert result.grid_pq["GRID_35_MINE"][0] == pytest.approx(10.0 + 100 * current**2 * r, abs=1e-6)
    assert result.loss_mw == pytest.approx(100 * current**2 * r, abs=1e-6)

    from perunit_study import criteria

    verdicts = {v.criterion: v for v in criteria.judge(criteria.Case(network, result, cfg, "normal"))}
    # 35 kV sits at 1.0 p.u., 3 % above its lower limit; 10 kV is 1.46 % low against -7 %: the nearer limit is the 35 kV one
    assert verdicts["voltage"].passed and verdicts["voltage"].margin == pytest.approx(0.03, abs=1e-9)
    cfg["voltage"]["normal"]["10"]["lower"] = -0.01
    tight = criteria.voltage(criteria.Case(network, result, cfg, "normal"))
    assert not tight.passed and tight.margin == pytest.approx(v - 1 + 0.01, abs=1e-9)
    assert verdicts["trafo_loading"].margin == pytest.approx(1 - current * 4, abs=1e-8)
    assert not verdicts["source_capacity"].evaluated and verdicts["grounding"].passed


def test_islanded_storage_balances_the_island_by_hand(cfg, kernel):
    """Islanded: BESS_A holds 1.0 p.u. at its terminal and carries load plus losses; nothing else feeds in."""
    network = NetworkModel(mini.mini_model(), cfg)
    ties = {"SW_TIE_NEW_35": True, "SW_TIE_LOAD_35": False, "SW_TIE_LOAD_10": False}
    state = network.initial_state({**ties, **mini.ISLAND}, config=cfg)
    result, state_out = solve(network, state, {"LOAD_I_IMPORTANT": -10.0}, config=cfg, kernel=kernel)
    assert result.converged and result.bus_vm_pu["BUS_BESS_A_LV"] == pytest.approx(1.0, abs=1e-12)
    p, q = result.source_pq["BESS_A"]
    assert set(result.source_pq) == {"BESS_A"}
    assert p == pytest.approx(10.0 + result.loss_mw, abs=1e-6) and q > 4.0  # load Q plus the reactive losses on the way
    assert state_out.switches["SW_ZIG_I"] and not state_out.switches["SW_ZIG_II"]
    from perunit_study import criteria

    capacity = criteria.source_capacity(criteria.Case(network, result, cfg, "normal"))
    assert capacity.passed and capacity.margin == pytest.approx(1 - math.hypot(p, q) / 25.2, abs=1e-9)
