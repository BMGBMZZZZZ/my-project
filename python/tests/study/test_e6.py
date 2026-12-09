"""E6: the droop power flow over the island modes and the static voltage stability margin (framework 9.4)."""

from __future__ import annotations

import csv
import json
import math
from types import SimpleNamespace

import pytest

import mini
from perunit_study import config as config_module
from perunit_study import e4, e6, provenance
from perunit_study.model import NetworkModel
from perunit_study.topology import NO_EVENT

from test_e3 import SMALL, small_e3  # noqa: F401  (the E3 run both parts read)


# --- the margin: one line and one load, by hand ---------------------------------

X, P0, COS_PHI = 0.2, 0.5, 0.9  # p.u.: a source of 1 p.u. behind a lossless reactance feeds a load of 0.5 p.u. at 0.9 lagging
TAN_PHI = math.tan(math.acos(COS_PHI))
# the largest load such a line carries: P = cos(phi) / (2 X (1 + sin(phi))) = 0.9 / (0.4 x 1.43589) = 1.56697 p.u.,
# 3.1339 times the load. At that load the voltage is 1 / sqrt(2 (1 + sin(phi))) = 0.5901 p.u.
P_MAX = COS_PHI / (2.0 * X * (1.0 + math.sin(math.acos(COS_PHI))))


def two_bus(p):
    """The voltage at the load of the two-bus system, upper solution; ``None`` beyond the nose."""
    q = p * TAN_PHI
    under = 0.25 - X * q - (X * p) ** 2
    return None if under < 0.0 else math.sqrt(0.5 - X * q + math.sqrt(under))


@pytest.fixture()
def one_line(monkeypatch, cfg_controls):
    """:func:`e6.load_margin` on the two-bus system: the power flow is the closed formula."""
    asked = []

    def answer(dispatch):
        v = two_bus(-dispatch["LOAD"])
        return SimpleNamespace(converged=v is not None, solved=True, bus_vm_pu={} if v is None else {"SOURCE": 1.0, "LOAD_BUS": v}, topology=SimpleNamespace(violations=[]))

    def solve_(network, state, dispatch, contingency, *, config, kernel):
        asked.append((-dispatch["LOAD"] / P0, config["solve"]["power_flow"]["init"]))
        return answer(dispatch), state

    def with_controls(network, state, dispatch, contingency, *, config, kernel, voltage_tier):
        return answer(dispatch), SimpleNamespace(taps={}, capacitors={}, converter_q={}), []

    monkeypatch.setattr(e6, "solve", solve_)
    monkeypatch.setattr(e6, "solve_with_controls", with_controls)
    monkeypatch.setattr(e6.criteria, "voltage_judged", lambda network, bus, config: True)
    network = SimpleNamespace(of_kind=lambda *kinds: [SimpleNamespace(id="LOAD")])
    state = SimpleNamespace(switches={})
    monkeypatch.setattr(e6, "State", lambda taps, capacitors, switches, converter_q: state)
    return lambda config=cfg_controls: e6.load_margin(network, state, {"LOAD": -P0, "SOURCE": 0.2}, None, config=config, kernel=None), asked


def test_the_margin_of_one_line_is_the_one_found_by_hand(one_line, cfg_controls):
    margin, asked = one_line
    rule = cfg_controls["voltage_stability"]
    assert (rule["method"], rule["max_factor"], rule["resolution"], rule["controls"], rule["report_lowest"]) == ("bisection_on_load_factor", 5.0, 0.01, "frozen_at_base_state", 10)
    assert P_MAX / P0 == pytest.approx(3.1339, abs=1e-4)
    found = margin()
    assert P_MAX / P0 - 0.01 < found["factor"] <= P_MAX / P0 and not found["at_cap"]
    assert found["margin_percent"] == pytest.approx(213.39, abs=1.0) and found["margin_percent"] == 100.0 * (found["factor"] - 1.0)
    # the state stored is that of the factor found, close to the nose: 0.59 p.u. there, a little above it one step before
    assert found["vm_min_bus_at_factor"] == "LOAD_BUS" and found["vm_min_pu_at_factor"] == two_bus(found["factor"] * P0)
    assert 0.5901 < found["vm_min_pu_at_factor"] < 0.66
    assert two_bus((found["factor"] + 0.01) * P0) is None  # one step of the resolution further there is no solution
    # every factor without a solution was tried a second time with the continuation of the kernel
    failed = [f for f, init in asked if init == "continuation"]
    assert failed and all(f > P_MAX / P0 for f in failed) and found["solves"] == len(asked)


def test_a_case_that_carries_the_largest_factor_is_at_the_cap(one_line, cfg_controls):
    margin, asked = one_line
    cfg_controls["voltage_stability"]["max_factor"] = 3.0
    found = margin(config_module.check(cfg_controls))
    assert found["at_cap"] and found["factor"] == 3.0 and found["margin_percent"] == 200.0 and found["solves"] == 2  # the load itself, the cap
    assert found["vm_min_pu_at_factor"] == two_bus(3.0 * P0)


def test_a_case_without_a_state_has_no_margin(one_line, cfg_controls, monkeypatch):
    margin, _ = one_line
    monkeypatch.setattr(e6, "scaled", lambda dispatch, network, factor: {"LOAD": -2.0 * factor})  # beyond the nose at the load of the section
    lost = e6.load_margin(SimpleNamespace(), SimpleNamespace(switches={}), {"LOAD": -2.0}, None, config=cfg_controls, kernel=None)
    assert lost["factor"] is None and lost["margin_percent"] is None and lost["note"] == "no solution at the load of the section"


@pytest.mark.parametrize("key, value", [("max_factor", 1.0), ("resolution", 0.0), ("method", "continuation"), ("controls", "following"), ("report_lowest", 0)])
def test_the_rules_of_the_margin_are_checked(cfg_controls, key, value):
    cfg_controls["voltage_stability"][key] = value
    with pytest.raises(config_module.ConfigError, match="voltage_stability"):
        config_module.check(cfg_controls)


# --- the margin on a network --------------------------------------------------

def test_loads_and_motors_are_raised_and_the_sources_stay(cfg):
    network = NetworkModel(mini.mini_model(), cfg)
    dispatch = {"BESS_A": 5.0, "PV_A": 8.0, "LOAD_I_IMPORTANT": -6.0, "MOTOR_I": -1.5, "GEN_A": 0.0}
    assert e6.scaled(dispatch, network, 2.5) == {"BESS_A": 5.0, "PV_A": 8.0, "LOAD_I_IMPORTANT": -15.0, "MOTOR_I": -3.75, "GEN_A": 0.0}


@pytest.mark.parametrize("pcc", ["MINE", "ISLAND"])
def test_the_factor_found_has_a_solution_and_the_next_step_has_none(cfg_controls, kernel, pcc):
    """Grid connected and off grid on the small network, with a cap high enough to find the nose."""
    cfg_controls["voltage_stability"]["max_factor"] = 40.0
    cfg = config_module.check(cfg_controls)
    network = NetworkModel(mini.mini_model(), cfg)
    state = network.initial_state({**mini.ALL_TIES, **getattr(mini, pcc)}, config=cfg)
    dispatch = {"BESS_A": 5.0, "BESS_C": -3.0, "PV_A": 8.0, "LOAD_I_IMPORTANT": -6.0, "LOAD_II_IMPORTANT": -4.0, "MOTOR_I": -1.5}
    found = e6.load_margin(network, state, dispatch, NO_EVENT, config=cfg, kernel=kernel)
    assert found["factor"] is not None and not found["at_cap"] and found["factor"] > 1.5
    assert found["margin_percent"] == pytest.approx(100.0 * (found["factor"] - 1.0))
    # the same search gives the same answer, and a coarser one an answer no higher than one of its steps away
    again = e6.load_margin(network, state, dispatch, NO_EVENT, config=cfg, kernel=kernel)
    assert again == found
    cfg["voltage_stability"]["resolution"] = 0.5
    coarse = e6.load_margin(network, state, dispatch, NO_EVENT, config=cfg, kernel=kernel)
    assert coarse["factor"] <= found["factor"] + 1e-9 and found["factor"] - coarse["factor"] < 0.5
    assert 0.3 < found["vm_min_pu_at_factor"] < 1.0 and found["vm_min_bus_at_factor"]


@pytest.fixture(scope="module")
def margin(small_e3, cases_root, sections_root, tmp_path_factory):  # noqa: F811
    e3_out, _ = small_e3
    out = tmp_path_factory.mktemp("margin")
    return out, e6.run_margin(e3_out, cases_root, sections_root, out, config=config_module.load(), topologies=("T1",), sections=SMALL)


def test_the_margin_is_made_for_the_cover_of_the_best_topology(margin, small_e3, cases_root, sections_root):  # noqa: F811
    out, summary = margin
    cover = e4.run(small_e3[0], cases_root, sections_root, None, topologies=("T1",), with_motor_start=False)
    modes = [m["mode"] for m in cover["topologies"]["T1"]["modes"]]
    assert summary["topology"] == "T1" and summary["modes"] == modes
    with open(out / "margin.csv", encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    # every scenario in every mode of the cover that is allowed in its grid state
    assert len(rows) == summary["cells"] and {r["mode"] for r in rows} <= set(modes) and {r["section"] for r in rows} == set(SMALL)
    assert summary["cells_with_a_margin"] + summary["cells_without_a_state"] == summary["cells"]
    with_margin = [r for r in rows if r["margin_percent"]]
    assert len(with_margin) == summary["cells_with_a_margin"] > 0
    assert all(float(r["margin_percent"]) == pytest.approx(100.0 * (float(r["factor"]) - 1.0), abs=1e-4) and 0.0 <= float(r["margin_percent"]) <= 400.0 for r in with_margin)
    assert sum(int(r["at_cap"]) for r in rows) == summary["cells_at_the_cap"]
    lowest = summary["lowest"]
    assert len(lowest) == min(10, len(with_margin)) and [x["margin_percent"] for x in lowest] == sorted(x["margin_percent"] for x in lowest)
    assert lowest[0]["margin_percent"] == summary["lowest_margin_percent"] == pytest.approx(min(float(r["margin_percent"]) for r in with_margin), abs=1e-4)
    passing = {(r["scenario"], r["mode"]) for r in rows if r["passed_e3"] == "1"}
    assert all((x["scenario"], x["mode"]) in passing for x in summary["lowest_among_cells_passing_e3"])


def test_results_name_what_they_rest_on(margin):
    out, summary = margin
    stored = json.loads((out / "margin_summary.json").read_text(encoding="utf-8"))
    assert stored == json.loads(json.dumps(summary))
    assert set(stored["inputs"]) == {"e3", "cases", "sections"} and stored["inputs"]["cases"]["commit"] and stored["config"]["sha256"]
    basis = stored["basis"]
    assert basis == json.loads(json.dumps(provenance.basis()))
    assert basis["criteria"]["version"] == stored["config"]["values"]["version"] == "1.8" and basis["framework"]["path"] == "docs/study/FRAMEWORK.md"
    if provenance.repository() is not None:
        assert basis["framework"]["version"] == "v1.8" and len(basis["framework"]["sha256"]) == 64


# --- droop over the island modes ---------------------------------------------

@pytest.fixture(scope="module")
def droop_run(small_e3, cases_root, sections_root, tmp_path_factory):  # noqa: F811
    e3_out, _ = small_e3
    out, work = tmp_path_factory.mktemp("droop"), tmp_path_factory.mktemp("droop_work")
    return e3_out, out, work, e6.run_droop(e3_out, cases_root, sections_root, out, config=config_module.load(), topologies=("T1",), sections=SMALL, work=work)


def test_every_island_cell_with_a_state_has_a_droop_record(droop_run):
    e3_out, out, _, summary = droop_run
    with open(out / "droop.csv", encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    stored = e6.stored_cells(e3_out, "T1")
    assert {r["mode"] for r in rows} <= {m for _, m in stored} and all(stored[(r["scenario"], r["mode"])]["pcc"] == "ISLAND" for r in rows)
    everything = summary["all"]
    assert everything["cells_with_a_state"] == len(rows) == everything["cells_with_islands_sharing"] + everything["cells_with_single_source_islands_only"] + sum(not int(r["islands"]) for r in rows)
    # active power: what the sources on droop feed in is what the power flow asks of them, to the tolerance of the iteration
    assert everything["largest_abs_balance_mw"] <= 1e-5
    for r in rows:
        if not r["df_hz"] or ";" in r["df_hz"] or not r["abs_df_max_hz"]:
            continue
        assert abs(float(r["df_hz"].rpartition(":")[2])) == pytest.approx(float(r["abs_df_max_hz"]), abs=1e-6)  # "source of the island:deviation"
        assert bool(r["flag"]) == (float(r["abs_df_max_hz"]) > 0.5)
    assert everything["flag_abs_df_hz"] == 0.5 and everything["cells_flagged"] == sum(bool(r["flag"]) for r in rows)


def test_islands_with_one_source_keep_the_state_of_e3(droop_run):
    """Acceptance 1 on the published inputs: one grid-forming source in every island, the stored numbers come back."""
    _, out, _, summary = droop_run
    everything = summary["all"]
    assert everything["single_source_cells_with_the_state_of_the_balancing_source"] == everything["cells_with_single_source_islands_only"]
    assert everything["single_source_cells_with_another_verdict"] == 0
    with open(out / "droop.csv", encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    single = [r for r in rows if int(r["islands"]) and not int(r["islands_sharing"])]
    assert all(r["passed_droop"] == r["passed_balancing_source"] and r["binding_droop"] == r["binding_balancing_source"] and r["same_state"] == "1" for r in single)


def test_cells_whose_verdict_differs_are_listed(droop_run):
    _, out, _, summary = droop_run
    with open(out / "droop.csv", encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    with open(out / "droop_differences.csv", encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        differences = list(reader)
        assert reader.fieldnames == list(rows[0])  # the columns are named also when the list is empty
    expected = [r for r in rows if int(r["islands_sharing"]) and r["passed_droop"] != r["passed_balancing_source"]]
    assert differences == expected and summary["all"]["cells_whose_verdict_differs"] == len(expected)
    assert summary["all"]["pass_with_balancing_source_fail_with_droop"] + summary["all"]["fail_with_balancing_source_pass_with_droop"] == len(expected)


def test_the_matrix_of_the_study_is_not_switched(droop_run, cfg_controls):
    """2026-12-09: the matrix of E3 is the one with droop; the other way of balancing is written beside it, to hold it against."""
    e3_out, out, work, summary = droop_run
    assert cfg_controls["droop"]["enabled"] is True
    assert not (out / "T1").exists() and summary["config"]["values"]["droop"]["enabled"] is True
    assert (work / "T1" / "matrix.csv").read_bytes() == (e3_out / "T1" / "matrix.csv").read_bytes()  # solved again with droop: the matrix of E3
    before, after = e4.Stored(work / "balancing_source" / "T1" / "matrix.csv"), e4.Stored(work / "T1" / "matrix.csv")
    assert before.modes == after.modes and set(before.passes) == set(after.passes)
    island = set(summary["topologies"]["T1"]["island_modes"])
    assert all(before.passes[k] == after.passes[k] for k in before.passes if k[1] not in island)  # grid-connected cells are copied
    changed = sum(before.passes[k] != after.passes[k] for k in before.passes)
    assert changed == summary["all"]["cells_whose_verdict_differs"] + summary["all"]["single_source_cells_with_another_verdict"]
    switched = summary["if_the_matrix_were_switched"]
    assert set(switched) == {"balancing_source", "with_droop", "order_changes", "cover_of_the_best_topology_changes"}
    assert switched["balancing_source"]["topologies"]["T1"]["scenarios_covered"] == summary["topologies"]["T1"]["scenarios_covered_balancing_source"]
    assert switched["with_droop"]["topologies"]["T1"]["scenarios_covered"] == summary["topologies"]["T1"]["scenarios_covered_with_droop_in_island_modes"]


def test_another_common_droop_scales_the_deviation(small_e3, cases_root, sections_root):  # noqa: F811
    """With no source at a limit the shares are those of 4 % and the deviation is in proportion to the droop."""
    e3_out, _ = small_e3
    four = e6.run_droop(e3_out, cases_root, sections_root, None, config=config_module.load(), topologies=("T1",), sections=("S004",))
    two = e6.run_droop(e3_out, cases_root, sections_root, None, config=config_module.load(), topologies=("T1",), sections=("S004",), percent=2.0)
    assert two["droop_percent"]["default"] == 2.0 and four["droop_percent"]["default"] == 4.0
    assert two["all"]["cells_with_a_state"] == four["all"]["cells_with_a_state"]
    if not four["all"]["cells_with_a_source_at_its_limit"] and four["all"]["largest_abs_df_hz"]:
        assert two["all"]["largest_abs_df_hz"] == pytest.approx(four["all"]["largest_abs_df_hz"] / 2.0, rel=1e-3)


def test_an_e3_run_of_another_configuration_is_refused(small_e3, cases_root, sections_root, cfg_controls):  # noqa: F811
    cfg_controls["tap_control"]["steps_each_side"] = 2
    with pytest.raises(Exception, match="configuration"):
        e6.run_margin(small_e3[0], cases_root, sections_root, None, config=config_module.check(cfg_controls), topologies=("T1",), sections=SMALL)


# --- solving less -------------------------------------------------------------

def test_another_common_droop_is_made_from_one_solve(small_e3, cases_root, sections_root, tmp_path):  # noqa: F811
    """2 % made from the cells solved with 4 % is what a solve with 2 % gives: same shares and verdicts, half the deviation."""
    e3_out, _ = small_e3
    cfg = config_module.load()
    four = e6.run_droop(e3_out, cases_root, sections_root, tmp_path, config=cfg, topologies=("T1",), sections=SMALL, also_percent=(2.0,))
    made = four["also"]["2"]
    assert made["made_from"] == {"droop_percent_solved": four["droop_percent"], "factor_on_every_frequency_deviation": 0.5}
    assert json.loads((tmp_path / "droop_2_percent_summary.json").read_text(encoding="utf-8")) == made
    solved = e6.run_droop(e3_out, cases_root, sections_root, tmp_path / "solved", config=cfg, topologies=("T1",), sections=SMALL, percent=2.0)
    assert made["droop_percent"] == solved["droop_percent"] and made["config"] == solved["config"]

    def same(a, b):
        if isinstance(a, dict):
            return set(a) == set(b) and all(same(a[k], b[k]) for k in a)
        if isinstance(a, float) and isinstance(b, float):
            return a == pytest.approx(b, rel=1e-9, abs=1e-9)
        return a == b

    assert same(made["all"], solved["all"]) and same(made["topologies"], solved["topologies"])
    assert four["all"]["largest_abs_df_hz"] == pytest.approx(2.0 * solved["all"]["largest_abs_df_hz"], rel=1e-9)
    # row by row: the rows of the solve with 2 %, from the cells of the solve with 4 %
    matrix = e6.island_matrix("T1", cases_root, sections_root, e6.with_droop(cfg), sections=SMALL)
    rows = e6.droop_rows("T1", matrix, e6.stored_cells(e3_out, "T1"), (0.5, e6.with_droop(cfg, 2.0)))
    with open(tmp_path / "solved" / "droop.csv", encoding="utf-8", newline="") as stream:
        stored = list(csv.DictReader(stream))
    assert len(rows) == len(stored) > 0
    for row, was in zip(rows, stored):
        assert {k: row[k] for k in ("scenario", "mode", "p_mw", "p0_mw", "at_limit", "flag")} == {k: was[k] for k in ("scenario", "mode", "p_mw", "p0_mw", "at_limit", "flag")}
        for mine, theirs in zip(row["df_hz"].split(";"), was["df_hz"].split(";")):
            assert mine.split(":")[0] == theirs.split(":")[0]
            assert (mine.split(":")[1] == theirs.split(":")[1] == "") or float(mine.split(":")[1]) == pytest.approx(float(theirs.split(":")[1]), abs=2e-6)


def test_droops_by_source_are_not_made_from_another_solve(cfg_controls):
    solved, other = e6.with_droop(cfg_controls), e6.with_droop(cfg_controls, 2.0)
    assert e6.droop_factor(solved, other) == 0.5
    named = e6.with_droop(cfg_controls, 2.0)
    named["droop"]["droop_percent"]["by_source"] = {"BESS_A": 3.0}
    with pytest.raises(config_module.ConfigError, match="by source"):
        e6.droop_factor(solved, named)
    other["droop"]["flag_abs_df_hz"] = 0.2
    with pytest.raises(config_module.ConfigError, match="more than the common droop"):
        e6.droop_factor(solved, other)


def test_solved_cell_by_cell_the_droop_rows_and_the_margins_are_the_same(droop_run, margin, small_e3, cases_root, sections_root, tmp_path):  # noqa: F811
    e3_out, _ = small_e3
    _, out, _, summary = droop_run
    full = e6.run_droop(e3_out, cases_root, sections_root, tmp_path / "droop", config=config_module.load(), topologies=("T1",), sections=SMALL, full=True)
    assert (tmp_path / "droop" / "droop.csv").read_bytes() == (out / "droop.csv").read_bytes()
    assert full["all"] == summary["all"]
    margin_out, found = margin
    again = e6.run_margin(e3_out, cases_root, sections_root, tmp_path / "margin", config=config_module.load(), topologies=("T1",), sections=SMALL, full=True)
    assert (tmp_path / "margin" / "margin.csv").read_bytes() == (margin_out / "margin.csv").read_bytes()
    assert again["power_flows_solved"] == again["power_flows_asked"] == found["power_flows_asked"] >= found["power_flows_solved"] > 0
