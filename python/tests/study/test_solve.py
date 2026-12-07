"""The solve function: network + input state -> result + output state."""

from __future__ import annotations

import pytest

import mini
from perunit_study import interfaces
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
    assert kernel.options == cfg["solve"]["power_flow"]
    # the output state: switch positions after the automatic actions, taps and capacitors as they went in
    assert state_out.switches["SW_ZIG_I"] and not state_out.switches["SW_ZIG_II"]
    assert not state.switches["SW_ZIG_I"] and state.switches["SW_ZIG_II"]
    assert state_out.taps == state.taps and state_out.capacitors == state.capacitors
    assert set(state_out.as_dict()) == {"taps", "capacitors", "switches"}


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


def test_taps_and_capacitor_steps_are_inputs_this_stage_refuses_to_move(model, cfg):
    state = model.initial_state({**mini.ALL_TIES, **mini.MINE}, config=cfg)
    with pytest.raises(interfaces.NotInThisStage, match="oltc"):
        solve(model, State({**state.taps, "TR_MAIN_I": 1}, state.capacitors, state.switches), DISPATCH, config=cfg, kernel=FakeKernel())
    with pytest.raises(interfaces.NotInThisStage, match="capacitor_switching"):
        solve(model, State(state.taps, {"CAP_LOAD_I": True}, state.switches), DISPATCH, config=cfg, kernel=FakeKernel())


def test_a_load_that_generates_is_refused(model, cfg):
    state = model.initial_state({**mini.ALL_TIES, **mini.MINE}, config=cfg)
    with pytest.raises(ValueError, match="cannot generate"):
        solve(model, state, {"LOAD_I_IMPORTANT": 1.0}, config=cfg, kernel=FakeKernel())
