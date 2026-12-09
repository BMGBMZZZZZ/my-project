"""The solve function: network + input state -> result + output state."""

from __future__ import annotations

import pytest

import mini
from perunit_study import config as config_module
from perunit_study.solve import solve
from perunit_study.state import State
from perunit_study.topology import Contingency


class FakeKernel:
    """Stands in for the three entries; records what it is asked to build."""

    def __init__(self, converged=True):
        self.converged = converged
        self.built = []

    def realise(self, model, scenario, out_of_service=()):
        self.built.append((scenario, set(out_of_service)))
        return object()

    def run_power_flow(self, net, **options):
        self.options = options
        return False if not self.converged else (_ for _ in ()).throw(AssertionError("reading results needs a real network"))


DISPATCH = {"BESS_A": 5.0, "BESS_C": -3.0, "PV_A": 8.0, "LOAD_I_IMPORTANT": -6.0, "LOAD_II_IMPORTANT": -4.0, "MOTOR_I": -1.5, "GEN_A": 0.0}


def test_scenario_follows_the_rules_of_the_stage(model, cfg):
    kernel = FakeKernel(converged=False)
    state = model.initial_state({**mini.ALL_TIES, **mini.ISLAND}, config=cfg)
    result, state_out = solve(model, state, DISPATCH, config=cfg, kernel=kernel)
    scenario, out = kernel.built[0]
    assert result.solved and not result.converged and out == set()
    assert scenario["sources"]["BESS_A"] == {"mode": "slack", "vm_pu": 1.0}  # the island's balancing node
    assert scenario["sources"]["BESS_C"] == {"mode": "pq", "p_mw": -3.0, "q_mvar": 0.0}  # unity power factor
    assert scenario["sources"]["PV_A"] == {"mode": "pq", "p_mw": 8.0, "q_mvar": 0.0}
    assert scenario["sources"]["GEN_A"] == {"mode": "off"}
    assert scenario["loads"]["LOAD_I_IMPORTANT"] == {"in_service": True, "p_mw": 6.0, "q_mvar": pytest.approx(2.4)}  # P/Q of the network file
    assert scenario["motors"]["MOTOR_I"]["loading_percent"] == pytest.approx(100 * 1.5 / (2.5 / 0.91))
    assert scenario["capacitors"] == {"CAP_LOAD_I": False}
    assert set(scenario["switches"]) == set(model.switch_items)  # pseudo switches are not the builder's
    assert kernel.options == {**cfg["solve"]["power_flow"], "enforce_q_lims": False}
    assert scenario["taps"] == state.taps and scenario["q_limits"] == {} and scenario["motor_starts"] == {}
    # the output state: switch positions after the automatic actions, taps and capacitors as they went in
    assert state_out.switches["SW_ZIG_I"] and not state_out.switches["SW_ZIG_II"]
    assert not state.switches["SW_ZIG_I"] and state.switches["SW_ZIG_II"]
    assert state_out.taps == state.taps and state_out.capacitors == state.capacitors
    assert set(state_out.as_dict()) == {"taps", "capacitors", "switches", "converter_q"} and state_out.converter_q == {}


def test_a_dispatched_generator_beside_storage_holds_its_voltage(model, cfg):
    kernel = FakeKernel(converged=False)
    state = model.initial_state({**mini.ALL_TIES, **mini.ISLAND}, config=cfg)
    solve(model, state, {**DISPATCH, "GEN_A": 7.0}, config=cfg, kernel=kernel)
    assert kernel.built[0][0]["sources"]["GEN_A"] == {"mode": "pv", "p_mw": 7.0, "vm_pu": 1.0}


def test_what_is_cut_off_is_switched_off_and_counted_as_unserved(model, cfg):
    kernel = FakeKernel(converged=False)
    state = model.initial_state({**mini.SPLIT, **mini.ISLAND}, config=cfg)
    fault = Contingency("F", "母线故障", dead_buses=frozenset({"BUS_LOAD_10_I"}))
    result, _ = solve(model, state, DISPATCH, fault, config=cfg, kernel=kernel)
    scenario, out = kernel.built[0]
    assert scenario["loads"]["LOAD_I_IMPORTANT"]["in_service"] is False and scenario["motors"]["MOTOR_I"]["in_service"] is False
    assert result.served == {"LOAD_I_IMPORTANT": False, "LOAD_II_IMPORTANT": True, "MOTOR_I": False}
    assert "TR_MAIN_I" in out


def test_no_power_flow_where_an_interlock_is_violated(model, cfg):
    kernel = FakeKernel()
    state = model.initial_state({**mini.SPLIT, **mini.MINE}, config=cfg)
    result, _ = solve(model, state, DISPATCH, config=cfg, kernel=kernel)
    assert not result.solved and kernel.built == [] and result.topology.violations


def test_taps_and_capacitor_steps_go_to_the_kernel_as_the_state_says(model, cfg):
    kernel = FakeKernel(converged=False)
    state = model.initial_state({**mini.ALL_TIES, **mini.MINE}, config=cfg)
    moved = State({**state.taps, "TR_MAIN_I": 1}, {"CAP_LOAD_I": True}, state.switches)
    _, state_out = solve(model, moved, DISPATCH, config=cfg, kernel=kernel)
    scenario = kernel.built[0][0]
    assert scenario["taps"]["TR_MAIN_I"] == 1 and scenario["taps"]["TR_MAIN_II"] == 0
    assert scenario["tap_changer"] == {"transformers": ["TR_MAIN_I", "TR_MAIN_II"], "side": "hv", "steps_each_side": 3, "step_percent": 2.5}
    assert scenario["capacitors"] == {"CAP_LOAD_I": True}
    assert state_out.taps == moved.taps and state_out.capacitors == moved.capacitors  # the solve moves neither


def test_with_controls_the_other_storage_converters_of_an_island_hold_their_voltage(model, cfg_controls):
    cfg_controls["controls"]["island_bess"] = "pv_with_q_limits"  # the rule of configuration 1.5: each holds its own terminal
    kernel = FakeKernel(converged=False)
    state = model.initial_state({**mini.ALL_TIES, **mini.ISLAND}, config=cfg_controls)
    solve(model, state, {**DISPATCH, "BESS_C": 0.0}, config=cfg_controls, kernel=kernel)
    scenario = kernel.built[0][0]
    assert scenario["sources"]["BESS_A"] == {"mode": "slack", "vm_pu": 1.0}
    assert scenario["sources"]["BESS_C"] == {"mode": "pv", "p_mw": 0.0, "vm_pu": 1.0}  # in service without active power
    assert scenario["q_limits"] == {"BESS_C": (pytest.approx(-5.04), pytest.approx(5.04))}  # of the network file
    assert scenario["sources"]["PV_A"] == {"mode": "pq", "p_mw": 8.0, "q_mvar": 0.0}  # grid following: unity power factor
    assert kernel.options["enforce_q_lims"] is True
    # grid connected, every converter runs at unity power factor
    kernel = FakeKernel(converged=False)
    solve(model, model.initial_state({**mini.ALL_TIES, **mini.MINE}, config=cfg_controls), DISPATCH, config=cfg_controls, kernel=kernel)
    assert kernel.built[0][0]["sources"]["BESS_C"] == {"mode": "pq", "p_mw": -3.0, "q_mvar": 0.0} and kernel.built[0][0]["q_limits"] == {}


def test_a_starting_motor_becomes_its_locked_rotor_impedance(model, cfg):
    kernel = FakeKernel(converged=False)
    state = model.initial_state({**mini.ALL_TIES, **mini.MINE}, config=cfg)
    solve(model, state, {**DISPATCH, "MOTOR_I": 0.0}, config=cfg, kernel=kernel, motor_start="MOTOR_I")
    p, q = kernel.built[0][0]["motor_starts"]["MOTOR_I"]
    s = 6.0 * 2.5 / (0.91 * 0.82)  # six times the rated apparent power
    assert (p, q) == (pytest.approx(0.2 * s), pytest.approx(s * (1 - 0.04) ** 0.5))
    with pytest.raises(ValueError, match="cannot start"):
        solve(model, state, DISPATCH, config=cfg, kernel=FakeKernel(), motor_start="MOTOR_I")


def test_a_load_that_generates_is_refused(model, cfg):
    state = model.initial_state({**mini.ALL_TIES, **mini.MINE}, config=cfg)
    with pytest.raises(ValueError, match="cannot generate"):
        solve(model, state, {"LOAD_I_IMPORTANT": 1.0}, config=cfg, kernel=FakeKernel())


# --- storage converters regulate the 35 kV bus of their section (confirmed 2026-12-08) ---

def test_reactive_power_is_shared_in_proportion_to_the_ratings_within_the_limits():
    from perunit_study.solve import share

    sn = {"A": 25.2, "B": 25.2, "C": 12.6}
    limits = {m: (-5.04, 5.04) for m in sn}
    # 5 Mvar on 63 MVA: 2 + 2 + 1
    assert share(5.0, ["A", "B", "C"], sn, limits, None) == ({"A": pytest.approx(2.0), "B": pytest.approx(2.0), "C": pytest.approx(1.0)}, [], True)
    # 14 Mvar: A and B would take 5.6 each and stop at 5.04; C takes what is left, 3.92, within its limit
    split, at_limit, placed = share(14.0, ["A", "B", "C"], sn, limits, None)
    assert split == {"A": 5.04, "B": 5.04, "C": pytest.approx(3.92)} and at_limit == ["A", "B"] and placed
    # 16 Mvar is more than the three may give: all at their limit, not placed
    split, at_limit, placed = share(16.0, ["A", "B", "C"], sn, limits, None)
    assert split == {"A": 5.04, "B": 5.04, "C": 5.04} and at_limit == ["A", "B", "C"] and not placed
    # the balancing converter has no limit: B stops at 5.04 (6.4 wanted), A and C share the other 10.96 as 2 to 1
    split, at_limit, placed = share(16.0, ["A", "B", "C"], sn, limits, "A")
    assert split == {"A": pytest.approx(10.96 * 2 / 3), "B": 5.04, "C": pytest.approx(10.96 / 3)} and at_limit == ["B"] and placed
    # 30 Mvar: B and C at their limit, the balancing converter carries the rest alone
    split, at_limit, placed = share(30.0, ["A", "B", "C"], sn, limits, "A")
    assert split == {"A": pytest.approx(30.0 - 10.08), "B": 5.04, "C": 5.04} and at_limit == ["B", "C"] and placed
    assert share(-16.0, ["A", "B", "C"], sn, limits, None)[0] == {"A": -5.04, "B": -5.04, "C": -5.04}


def test_groups_follow_the_sections_and_the_ties(model, cfg_controls):
    from perunit_study.solve import regulation_groups
    from perunit_study.topology import NO_EVENT, analyse

    def groups(ties, pcc, config=cfg_controls):
        state = model.initial_state({**ties, **pcc}, config=config)
        return [(g.bus, g.members, g.reference) for g in regulation_groups(model, analyse(model, state.switches, {}, NO_EVENT, config), config)]

    assert model.section_bus("BESS_A") == "BUS_NEW_35_I" and model.section_bus("BESS_C") == "BUS_NEW_35_II"
    # the tie of the new-energy station closed: one group at the bus of the lowest ID, the balancing converter in it
    assert groups({"SW_TIE_NEW_35": True, "SW_TIE_LOAD_35": False, "SW_TIE_LOAD_10": False}, mini.ISLAND) == [("BUS_NEW_35_I", ["BESS_A", "BESS_C"], "BESS_A")]
    # open: a group per section; one island, so only the first has the balancing converter
    assert groups(mini.ALL_TIES, mini.ISLAND) == [("BUS_NEW_35_I", ["BESS_A"], "BESS_A"), ("BUS_NEW_35_II", ["BESS_C"], None)]
    # two islands: each group has its own
    assert groups(mini.SPLIT, mini.ISLAND) == [("BUS_NEW_35_I", ["BESS_A"], "BESS_A"), ("BUS_NEW_35_II", ["BESS_C"], "BESS_C")]
    assert groups(mini.ALL_TIES, mini.MINE) == []  # grid connected: nothing to regulate
    for other in ("pv_with_q_limits", "pq_unity"):
        cfg_controls["controls"]["island_bess"] = other
        assert groups(mini.ALL_TIES, mini.ISLAND) == []
    cfg_controls["controls"].update(island_bess="regulate_section_bus", enabled=False)
    assert groups(mini.ALL_TIES, mini.ISLAND) == []  # the baseline of E2 regulates nothing


def test_storage_converters_hold_the_bus_of_their_section_against_pandapower(model, cfg_controls, kernel):
    """One group of two equal converters, the tie closed: the bus at 1.0 p.u., the reactive power in halves.

    Checked with pandapower 3.5.6: the converters as plain PQ sources with the power found, the balancing one
    as the slack at the terminal voltage found. The same state has to come back, with the bus at its target.
    """
    cfg_controls = config_module.with_balancing_source(cfg_controls)  # the numbers below are those of one balancing source per island
    import pandapower as pp

    ties = {"SW_TIE_NEW_35": True, "SW_TIE_LOAD_35": False, "SW_TIE_LOAD_10": False}
    dispatch = {"LOAD_I_IMPORTANT": -10.0, "LOAD_II_IMPORTANT": -10.0, "BESS_C": 5.0, "PV_A": 3.0}
    state = model.initial_state({**ties, **mini.ISLAND}, config=cfg_controls)
    result, _ = solve(model, state, dispatch, config=cfg_controls, kernel=kernel)
    assert result.converged and 2 <= result.power_flows <= 8
    assert result.bus_vm_pu["BUS_NEW_35_I"] == pytest.approx(1.0, abs=1e-9) and result.bus_vm_pu["BUS_BESS_A_LV"] > 1.0  # the terminals sit above the bus
    (p_a, q_a), (p_c, q_c) = result.source_pq["BESS_A"], result.source_pq["BESS_C"]
    assert p_c == 5.0 and q_a == pytest.approx(q_c, abs=1e-9) and 0.0 < q_c < 5.04  # equal ratings: equal shares
    assert result.regulation == [{"bus": "BUS_NEW_35_I", "members": ["BESS_A", "BESS_C"], "held": True, "at_limit": []}]
    assert max(abs(x) for pq in result.regulator_pq.values() for x in pq) <= 1e-4  # nothing is left at the stand-in source
    # pandapower, without the stand-in source
    scenario = {k: v for k, v in result.scenario.items() if k != "bus_regulators"}
    scenario["sources"] = {**scenario["sources"], "BESS_A": {"mode": "slack", "vm_pu": result.bus_vm_pu["BUS_BESS_A_LV"]}}
    net = kernel.build_network(model.data, scenario, result.topology.out_of_service)
    pp.runpp(net, init="dc", tolerance_mva=1e-8, numba=False)
    bus = net.tr4_metadata["ac_bus_indices"]
    assert float(net.res_bus.vm_pu.at[bus["BUS_NEW_35_I"]]) == pytest.approx(1.0, abs=1e-6)
    table, index = net.tr4_metadata["equipment_indices"]["BESS_A"]
    assert float(net[f"res_{table}"].p_mw.at[index]) == pytest.approx(p_a, abs=1e-4) and float(net[f"res_{table}"].q_mvar.at[index]) == pytest.approx(q_a, abs=1e-4)
    for name, vm in result.bus_vm_pu.items():
        assert float(net.res_bus.vm_pu.at[bus[name]]) == pytest.approx(vm, abs=1e-6), name


def test_a_group_at_its_limits_no_longer_holds_its_bus(model, cfg_controls, kernel):
    """Two sections joined at 10 kV only: section II has one converter and no balancing one.

    Heavy load on side II: BESS_C stops at 5.04 Mvar and its bus falls below the target; the group of the
    balancing converter, which has no limit, still holds its own.
    """
    state = model.initial_state({**mini.COUPLED_AT_10, **mini.ISLAND}, config=cfg_controls)
    result, _ = solve(model, state, {"LOAD_I_IMPORTANT": -10.0, "LOAD_II_IMPORTANT": -22.0}, config=cfg_controls, kernel=kernel)
    assert result.converged
    by_bus = {g["bus"]: g for g in result.regulation}
    assert by_bus["BUS_NEW_35_I"]["held"] and not by_bus["BUS_NEW_35_II"]["held"] and by_bus["BUS_NEW_35_II"]["at_limit"] == ["BESS_C"]
    assert result.source_pq["BESS_C"][1] == pytest.approx(5.04) and result.source_pq["BESS_A"][1] > 5.04  # the balancing one is not limited
    assert result.bus_vm_pu["BUS_NEW_35_I"] == pytest.approx(1.0, abs=1e-9) and result.bus_vm_pu["BUS_NEW_35_II"] < 0.99
    # light load: both hold
    result, _ = solve(model, state, {"LOAD_I_IMPORTANT": -5.0, "LOAD_II_IMPORTANT": -5.0}, config=cfg_controls, kernel=kernel)
    assert all(g["held"] for g in result.regulation) and result.bus_vm_pu["BUS_NEW_35_II"] == pytest.approx(1.0, abs=1e-9)


def test_the_baseline_without_controls_is_untouched_by_the_regulation(model, cfg, cfg_controls, kernel):
    state = model.initial_state({**mini.ALL_TIES, **mini.ISLAND}, config=cfg)
    result, _ = solve(model, state, {"LOAD_I_IMPORTANT": -10.0}, config=cfg, kernel=kernel)
    assert result.power_flows == 1 and result.regulation == [] and result.bus_vm_pu["BUS_BESS_A_LV"] == pytest.approx(1.0, abs=1e-12)
    assert result.scenario["sources"]["BESS_A"] == {"mode": "slack", "vm_pu": 1.0} and "bus_regulators" not in result.scenario

