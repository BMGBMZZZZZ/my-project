"""The control loops: capacitors, tap changers, and the hand-worked cases of framework 10."""

from __future__ import annotations

import math

import pytest

import mini
from perunit_study import config as config_module
from perunit_study import criteria
from perunit_study.control import capacitor_step_effect, pcc_reactive_limit, solve_with_controls, tap_groups
from perunit_study.model import NetworkModel
from perunit_study.solve import solve
from perunit_study.state import State
from perunit_study.topology import Contingency

ONE_SIDE = {"SW_TIE_NEW_35": True, "SW_TIE_LOAD_35": False, "SW_TIE_LOAD_10": False}  # each main transformer on its own


@pytest.fixture()
def network(cfg_controls):
    return NetworkModel(mini.mini_model(), cfg_controls)


def test_without_controls_nothing_moves(cfg, kernel):
    network = NetworkModel(mini.mini_model(), cfg)
    state = network.initial_state({**ONE_SIDE, **mini.MINE}, config=cfg)
    result, out, log = solve_with_controls(network, state, {"LOAD_I_IMPORTANT": -20.0}, config=cfg, kernel=kernel)
    plain, _ = solve(network, state, {"LOAD_I_IMPORTANT": -20.0}, config=cfg, kernel=kernel)
    assert result.bus_vm_pu == plain.bus_vm_pu and (log.rounds, log.solves) == (0, 1)
    assert out.taps == state.taps and out.capacitors == state.capacitors


def test_tap_changer_by_hand(network, cfg_controls, kernel):
    """One transformer, one load of 10 + j4 MVA behind a slack at 1.0 p.u.

    At the rated position the 10 kV voltage is 0.985382 p.u. (the case of
    the E2 tests): 1.46 % low, outside the dead band of 1.25 %. One step
    down on the high-voltage side makes the ratio 0.975, which is a source
    of 1/0.975 p.u. behind the same impedance:
    u^2 + (2 (P r + Q x) - E^2) u + |S|^2 |z|^2 = 0 with u = V^2 gives
    1.011421 p.u., inside the band. One step, and the changer rests.
    """
    state = network.initial_state({**ONE_SIDE, **mini.MINE}, config=cfg_controls)
    result, out, log = solve_with_controls(network, state, {"LOAD_I_IMPORTANT": -10.0}, config=cfg_controls, kernel=kernel)

    r, x = 0.5 / 100 * 4, math.sqrt(7.5**2 - 0.5**2) / 100 * 4
    p, q, e = 0.10, 0.04, 1 / 0.975
    a = e * e - 2 * (p * r + q * x)
    v = math.sqrt((a + math.sqrt(a * a - 4 * (p * p + q * q) * (r * r + x * x))) / 2)
    assert v == pytest.approx(1.011421, abs=1e-6)  # the number worked out on paper
    assert result.bus_vm_pu["BUS_LOAD_10_I"] == pytest.approx(v, abs=1e-9)
    assert log.before.bus_vm_pu["BUS_LOAD_10_I"] == pytest.approx(0.985382, abs=1e-6)  # the voltage before the controls (framework 5.2)
    assert (out.taps["TR_MAIN_I"], out.taps["TR_MAIN_II"]) == (-1, 0)  # the unloaded transformer sits at 1.0 p.u. and stays
    assert (log.tap_changes, log.capacitor_changes, log.converged) == (1, 0, True)
    assert out.taps["TR_BESS_A"] == 0  # transformers without a changer never move
    # how far the range was used: one step tried, a second pass that rests, no step refused
    assert (log.tap_abs_max, log.tap_rounds_max, log.tap_blocked) == (1, 2, False)


def test_inside_the_dead_band_the_changer_rests(network, cfg_controls, kernel):
    state = network.initial_state({**ONE_SIDE, **mini.MINE}, config=cfg_controls)
    _, out, log = solve_with_controls(network, state, {"LOAD_I_IMPORTANT": -5.0}, config=cfg_controls, kernel=kernel)
    assert out.taps["TR_MAIN_I"] == 0 and log.tap_changes == 0
    assert (log.tap_abs_max, log.tap_rounds_max, log.tap_blocked) == (0, 1, False)


def test_the_changer_stops_at_its_last_position(network, cfg_controls, kernel):
    cfg_controls["tap_control"]["target_vm_pu"] = 1.2  # out of reach
    state = network.initial_state({**ONE_SIDE, **mini.MINE}, config=cfg_controls)
    _, out, log = solve_with_controls(network, state, {"LOAD_I_IMPORTANT": -10.0}, config=cfg_controls, kernel=kernel)
    assert out.taps["TR_MAIN_I"] == -3 and out.taps["TR_MAIN_II"] == -3
    assert log.tap_abs_max == 3 and log.tap_blocked  # held back by the range: a wider one would go on


def test_transformers_in_parallel_step_together(network, cfg_controls, kernel):
    cfg_controls["capacitor_control"]["grid_connected"] = "none"
    state = network.initial_state({**mini.ALL_TIES, **mini.MINE}, config=cfg_controls)
    dispatch = {"LOAD_I_IMPORTANT": -22.0, "LOAD_II_IMPORTANT": -4.0}
    result, out, _ = solve_with_controls(network, state, dispatch, config=cfg_controls, kernel=kernel)
    assert tap_groups(network, result, cfg_controls) == [["TR_MAIN_I", "TR_MAIN_II"]]
    assert out.taps["TR_MAIN_I"] == out.taps["TR_MAIN_II"] == -1
    assert abs(result.bus_vm_pu["BUS_LOAD_10_I"] - 1.0) <= 0.0125
    # equal positions, equal transformers: no circulating current, the load is shared evenly
    assert result.trafo_loading_percent["TR_MAIN_I"] == pytest.approx(result.trafo_loading_percent["TR_MAIN_II"], abs=1e-6)


def test_the_changer_is_blocked_while_a_generator_forms_the_10kv(network, cfg_controls, kernel):
    cfg_controls["station_separation"]["enabled"] = False  # keep the transformer in, so that there is something to block
    state = network.initial_state({**mini.SPLIT, **mini.ISLAND}, config=cfg_controls)
    event = Contingency("O", "元件N-1", outages=frozenset({"LINE_STATION_I"}))
    result, out, _ = solve_with_controls(network, state, {"LOAD_I_IMPORTANT": -10.0, "LOAD_II_IMPORTANT": -10.0}, event, config=cfg_controls, kernel=kernel)
    island = result.topology.island_of("BUS_LOAD_10_I")
    assert island.reference == ("generator", "GEN_A")
    assert tap_groups(network, result, cfg_controls) == [["TR_MAIN_II"]]  # only the side a converter forms
    assert out.taps["TR_MAIN_I"] == 0


def test_capacitor_grid_connected_by_hand(network, cfg_controls, kernel):
    """Power factor target 0.95: Q may be up to P tan(acos 0.95) = 0.3287 P.

    Load 20 + j8 MVA: 9.48 Mvar are drawn at the PCC against 6.61 allowed, so
    the 5 Mvar step goes in; 4.08 Mvar remain, which is within the target.
    Load 10 + j4 MVA: 4.36 Mvar against 3.29 allowed, but the step would
    send about 0.7 Mvar back to the grid, so it is not taken.
    """
    cfg_controls["tap_control"]["transformers"] = []  # the capacitor rule on its own
    cfg_controls["controls"]["grid_bess"] = "none"
    state = network.initial_state({**ONE_SIDE, **mini.MINE}, config=cfg_controls)
    assert pcc_reactive_limit(20.0, cfg_controls) == pytest.approx(20.0 * math.tan(math.acos(0.95))) == pytest.approx(6.5737, abs=1e-4)

    result, out, log = solve_with_controls(network, state, {"LOAD_I_IMPORTANT": -20.0}, config=cfg_controls, kernel=kernel)
    p0, q0 = log.before.grid_pq["GRID_35_MINE"]
    p1, q1 = result.grid_pq["GRID_35_MINE"]
    assert q0 > pcc_reactive_limit(p0, cfg_controls) and out.capacitors["CAP_LOAD_I"] is True and log.capacitor_changes == 1
    assert 0.0 <= q1 <= pcc_reactive_limit(p1, cfg_controls)
    # the step is 5 Mvar at rated voltage; it gives V^2 times that, and the reactive loss of the transformer falls with the current
    v = result.bus_vm_pu["BUS_LOAD_10_I"]
    x = math.sqrt(7.5**2 - 0.5**2) / 100 * 4
    loss = lambda p, q, vm: 100 * (p * p + q * q) / 1e4 / (vm * vm) * x  # noqa: E731
    assert q1 == pytest.approx(8.0 - 5.0 * v * v + loss(20.0, 8.0 - 5.0 * v * v, v), abs=1e-6)

    result, out, log = solve_with_controls(network, state, {"LOAD_I_IMPORTANT": -10.0}, config=cfg_controls, kernel=kernel)
    p, q = result.grid_pq["GRID_35_MINE"]
    assert q > pcc_reactive_limit(p, cfg_controls) and out.capacitors["CAP_LOAD_I"] is False and log.capacitor_changes == 0
    assert log.solves == 2  # the start and the trial with the step in, which was dropped


def test_a_capacitor_that_sends_reactive_power_back_is_switched_out(network, cfg_controls, kernel):
    cfg_controls["tap_control"]["transformers"] = []
    state = network.initial_state({**ONE_SIDE, **mini.MINE}, config=cfg_controls)
    state = type(state)(state.taps, {"CAP_LOAD_I": True}, state.switches)
    result, out, _ = solve_with_controls(network, state, {"LOAD_I_IMPORTANT": -5.0}, config=cfg_controls, kernel=kernel)
    assert out.capacitors["CAP_LOAD_I"] is False and result.grid_pq["GRID_35_MINE"][1] > 0.0


def test_storage_converters_make_up_what_the_capacitors_leave(network, cfg_controls, kernel):
    """Grid connected, the storage converters feed in what is missing to the power factor target, and no more.

    Load 10 + j4 MVA: 4.36 Mvar are drawn against 3.29 allowed and the 5 Mvar
    step is not taken (it would send reactive power back). The two storage
    converters, equal in rating and without active power, feed in the
    difference, about 1.07 Mvar less what the lower current saves in the
    transformer, half each; the PCC ends at the limit. Load 20 + j8 MVA: the
    step goes in and is enough, the converters stay at zero.
    """
    cfg_controls["tap_control"]["transformers"] = []
    state = network.initial_state({**ONE_SIDE, **mini.MINE}, config=cfg_controls)
    result, out, log = solve_with_controls(network, state, {"LOAD_I_IMPORTANT": -10.0}, config=cfg_controls, kernel=kernel)
    p0, q0 = log.before.grid_pq["GRID_35_MINE"]
    p, q = result.grid_pq["GRID_35_MINE"]
    assert out.capacitors["CAP_LOAD_I"] is False and q0 - pcc_reactive_limit(p0, cfg_controls) == pytest.approx(1.07, abs=0.01)
    assert q == pytest.approx(pcc_reactive_limit(p, cfg_controls), abs=0.002)  # at the limit, within the tolerance of the loop
    assert set(out.converter_q) == {"BESS_A", "BESS_C"} and out.converter_q["BESS_A"] == pytest.approx(out.converter_q["BESS_C"])
    total = sum(out.converter_q.values())
    assert 0.95 < total < 1.07 and total == pytest.approx(q0 - q, abs=0.05)  # what the PCC no longer draws, but for the losses
    assert result.source_pq["BESS_A"] == pytest.approx((0.0, out.converter_q["BESS_A"]), abs=1e-9)  # in service with no active power
    assert log.converter_q_changes >= 1 and not log.notes
    assert criteria.pcc_power_factor(criteria.Case(network, result, cfg_controls)).passed

    # a limit of 0.3 Mvar each: 0.6 Mvar is all there is, the PCC stays short and the criterion fails
    for item in network.data["converters"]:
        if item["kind"] == "bess":
            item["q_max_mvar_source"] = 0.3
    result, out, log = solve_with_controls(network, state, {"LOAD_I_IMPORTANT": -10.0}, config=cfg_controls, kernel=kernel)
    assert out.converter_q == {"BESS_A": pytest.approx(0.3), "BESS_C": pytest.approx(0.3)}
    assert log.notes == ["storage converters at their reactive limit"]
    assert not criteria.pcc_power_factor(criteria.Case(network, result, cfg_controls)).passed

    result, out, log = solve_with_controls(network, state, {"LOAD_I_IMPORTANT": -20.0}, config=cfg_controls, kernel=kernel)
    assert out.capacitors["CAP_LOAD_I"] is True and out.converter_q == {} and log.converter_q_changes == 0
    assert "BESS_A" not in result.source_pq


def test_storage_converters_never_absorb_and_only_those_connected_take_part(network, cfg_controls, kernel):
    cfg_controls["tap_control"]["transformers"] = []
    state = network.initial_state({**ONE_SIDE, **mini.MINE}, config=cfg_controls)
    # a capacitor left in sends reactive power back: it is switched out, the converters do not absorb
    left_in = type(state)(state.taps, {"CAP_LOAD_I": True}, state.switches)
    result, out, _ = solve_with_controls(network, left_in, {"LOAD_I_IMPORTANT": -5.0}, config=cfg_controls, kernel=kernel)
    assert out.capacitors["CAP_LOAD_I"] is False and all(v > 0.0 for v in out.converter_q.values())
    # one converter disconnected: the other one carries all of it
    opened = state.with_switches({"SW_LINE_BESS_C": False})
    result, out, _ = solve_with_controls(network, opened, {"LOAD_I_IMPORTANT": -10.0}, config=cfg_controls, kernel=kernel)
    assert set(out.converter_q) == {"BESS_A"} and "BESS_C" not in result.source_pq
    # off grid the set-points of the grid-connected rule play no part
    island = network.initial_state({**ONE_SIDE, **mini.ISLAND}, config=cfg_controls)
    _, out, _ = solve_with_controls(network, island, {"LOAD_I_IMPORTANT": -10.0}, config=cfg_controls, kernel=kernel)
    assert out.converter_q == {}


def test_capacitor_enumeration_off_grid_by_hand(network, cfg_controls, kernel):
    """Off grid every combination is solved; with one capacitor there are two.

    Load 10 + j4 MVA: without the step the storage converters give
    2.10 + 2.63 = 4.73 Mvar, with it |-0.44| + 0.08 = 0.52 Mvar. Both keep
    the voltages in band, so the step goes in. Load 1 + j0.4 MVA: 0.41 Mvar
    without, about 4.6 Mvar absorbed with it: it stays out. The numbers are
    those of converters that hold their own terminals (``pv_with_q_limits``).
    """
    cfg_controls = config_module.with_balancing_source(cfg_controls)  # the numbers below are those of one balancing source per island
    cfg_controls["controls"]["island_bess"] = "pv_with_q_limits"
    state = network.initial_state({**ONE_SIDE, **mini.ISLAND}, config=cfg_controls)

    def bess_q(result):
        return sum(abs(q) for s, (_, q) in result.source_pq.items() if s.startswith("BESS"))

    result, out, log = solve_with_controls(network, state, {"LOAD_I_IMPORTANT": -10.0}, config=cfg_controls, kernel=kernel)
    assert out.capacitors["CAP_LOAD_I"] is True and log.capacitor_changes == 1
    assert bess_q(log.before) == pytest.approx(4.728, abs=1e-3) and bess_q(result) == pytest.approx(0.519, abs=1e-3)
    assert log.solves == 2 and log.converged  # the start and the one other combination; an enumeration is not repeated

    result, out, log = solve_with_controls(network, state, {"LOAD_I_IMPORTANT": -1.0}, config=cfg_controls, kernel=kernel)
    assert out.capacitors["CAP_LOAD_I"] is False and bess_q(result) == pytest.approx(0.407, abs=1e-3)


def test_a_combination_outside_the_voltage_band_is_not_taken(network, cfg_controls, kernel):
    state = network.initial_state({**ONE_SIDE, **mini.ISLAND}, config=cfg_controls)
    cfg_controls["tap_control"]["transformers"] = []
    free, out_free, _ = solve_with_controls(network, state, {"LOAD_I_IMPORTANT": -10.0}, config=cfg_controls, kernel=kernel)
    assert out_free.capacitors["CAP_LOAD_I"] is True
    # forbid any voltage above what the combination with the step in reaches: the other one is taken, whatever it costs
    v_in = max(v for b, v in free.bus_vm_pu.items() if b in network.station_buses)  # the judged buses
    for level in ("35", "10"):
        cfg_controls["voltage"]["normal"][level]["upper"] = v_in - 1.0 - 1e-6
    _, out, _ = solve_with_controls(network, state, {"LOAD_I_IMPORTANT": -10.0}, config=cfg_controls, kernel=kernel)
    assert out.capacitors["CAP_LOAD_I"] is False


def test_other_storage_converters_are_held_at_their_reactive_limit(network, cfg_controls, kernel):
    for item in network.data["converters"]:
        if item["id"] == "BESS_C":
            item["q_max_mvar_source"] = 1.0
    cfg_controls["capacitor_control"]["island"] = "none"
    cfg_controls["controls"]["island_bess"] = "pv_with_q_limits"  # each converter holds its own terminal
    state = network.initial_state({**ONE_SIDE, **mini.ISLAND}, config=cfg_controls)
    result, _, _ = solve_with_controls(network, state, {"LOAD_I_IMPORTANT": -10.0}, config=cfg_controls, kernel=kernel)
    assert result.source_pq["BESS_C"][1] == pytest.approx(1.0, abs=1e-6)  # 2.6 Mvar wanted, 1.0 allowed
    assert result.bus_vm_pu["BUS_BESS_C_LV"] < 1.0  # at the limit it no longer holds its voltage
    assert result.bus_vm_pu["BUS_BESS_A_LV"] == pytest.approx(1.0, abs=1e-12)  # the balancing converter does


# --- recorded, not judged: the voltage change of one capacitor step (framework 5.2) ---

def test_capacitor_step_grid_connected_by_hand(network, cfg_controls, kernel):
    """Load 20 + j8 MVA behind one 25 MVA transformer; the controls put the 5 Mvar group in.

    Taking it out again with the tap frozen: the reactive power through the
    transformer rises by about 5 Mvar x V^2, and the 10 kV voltage falls by
    about X dQ / V with X = sqrt(7.5^2 - 0.5^2) % x 100 / 25 = 0.2993 p.u.
    on 100 MVA, that is 0.2993 x 0.05 = 0.015 p.u. The 35 kV bus is held by
    the grid, which is an ideal source in the power flow: no change there.
    """
    dispatch = {"LOAD_I_IMPORTANT": -20.0}
    state = network.initial_state({**ONE_SIDE, **mini.MINE}, config=cfg_controls)
    result, settled, _ = solve_with_controls(network, state, dispatch, config=cfg_controls, kernel=kernel)
    assert settled.capacitors["CAP_LOAD_I"] is True
    effect = capacitor_step_effect(network, state, settled, result, dispatch, config=cfg_controls, kernel=kernel)
    (step,) = effect["steps"]
    assert (step["capacitor"], step["direction"], step["bus"], step["converged"]) == ("CAP_LOAD_I", "out", "BUS_LOAD_10_I", True)
    assert step["dv_own_bus_pu"] == pytest.approx(-0.2993 * 0.05, rel=0.12) and step["dv_max_bus"] == "BUS_LOAD_10_I"
    # exactly: the solve with the group out and everything else as the controls left it
    frozen = State(dict(settled.taps), {**settled.capacitors, "CAP_LOAD_I": False}, dict(state.switches))
    after, _ = solve(network, frozen, dispatch, config=cfg_controls, kernel=kernel)
    assert step["dv_own_bus_pu"] == after.bus_vm_pu["BUS_LOAD_10_I"] - result.bus_vm_pu["BUS_LOAD_10_I"]
    assert after.bus_vm_pu["BUS_LOAD_35_I"] == pytest.approx(result.bus_vm_pu["BUS_LOAD_35_I"], abs=1e-12)
    assert (effect["dv_max_pu"], effect["dv_own_bus_max_pu"], effect["solves"], effect["not_converged"]) == (step["dv_max_pu"], step["dv_own_bus_pu"], 1, 0)
    assert effect["dv_max_step"] == "CAP_LOAD_I:out@BUS_LOAD_10_I" and effect["dv_own_bus_max_step"] == "CAP_LOAD_I:out"


def test_capacitor_step_off_grid_is_taken_after_the_grid_forming_sources_answered(network, cfg_controls, kernel):
    dispatch = {"LOAD_I_IMPORTANT": -1.0}
    state = network.initial_state({**ONE_SIDE, **mini.ISLAND}, config=cfg_controls)
    result, settled, _ = solve_with_controls(network, state, dispatch, config=cfg_controls, kernel=kernel)
    assert settled.capacitors["CAP_LOAD_I"] is False  # light load: the group stays out
    effect = capacitor_step_effect(network, state, settled, result, dispatch, config=cfg_controls, kernel=kernel)
    (step,) = effect["steps"]
    assert step["direction"] == "in" and 0.0 < step["dv_own_bus_pu"] < 0.03  # the voltage rises; the converters hold their terminals
    assert abs(step["dv_max_pu"]) >= abs(step["dv_own_bus_pu"])


def test_capacitor_step_is_not_recorded_where_the_rule_says_so(network, cfg_controls, kernel):
    dispatch = {"LOAD_I_IMPORTANT": -20.0}
    state = network.initial_state({**ONE_SIDE, **mini.MINE}, config=cfg_controls)
    result, settled, _ = solve_with_controls(network, state, dispatch, config=cfg_controls, kernel=kernel)
    cfg_controls["capacitor_step"]["applies_when"] = "island"
    assert capacitor_step_effect(network, state, settled, result, dispatch, config=cfg_controls, kernel=kernel) is None
    cfg_controls["capacitor_step"].update(applies_when="always", enabled=False)
    assert capacitor_step_effect(network, state, settled, result, dispatch, config=cfg_controls, kernel=kernel) is None
    # no group connected to an energized bus: nothing to switch
    cfg_controls["capacitor_step"]["enabled"] = True
    event = Contingency("BUSFAULT_BUS_LOAD_10_I", "母线故障", dead_buses=frozenset({"BUS_LOAD_10_I"}))
    result, settled, _ = solve_with_controls(network, state, {"LOAD_II_IMPORTANT": -5.0}, event, config=cfg_controls, kernel=kernel)
    assert capacitor_step_effect(network, state, settled, result, {"LOAD_II_IMPORTANT": -5.0}, event, config=cfg_controls, kernel=kernel) is None


def test_capacitor_step_grid_connected_is_corrected_for_the_grid_impedance(network, cfg_controls, kernel):
    """The grid is an ideal source in the power flow; the judged change adds dQ / S"k min (confirmed 2026-12-08).

    One 5 Mvar group out, grid of 711.2 MVA: -5 / 711.2 = -0.00703 p.u. at every bus.
    """
    dispatch = {"LOAD_I_IMPORTANT": -20.0}
    state = network.initial_state({**ONE_SIDE, **mini.MINE}, config=cfg_controls)
    result, settled, _ = solve_with_controls(network, state, dispatch, config=cfg_controls, kernel=kernel)
    effect = capacitor_step_effect(network, state, settled, result, dispatch, config=cfg_controls, kernel=kernel)
    (step,) = effect["steps"]
    assert step["direction"] == "out" and step["correction_pu"] == pytest.approx(-5.0 / 711.2) == pytest.approx(-0.00703, abs=1e-5)
    assert effect["dv_judged_pu"] == pytest.approx(effect["dv_max_pu"] - 5.0 / 711.2, abs=1e-12) and effect["dv_judged_step"] == "CAP_LOAD_I:out@BUS_LOAD_10_I"
    assert effect["correction_pu"] == step["correction_pu"]
    cfg_controls["capacitor_step"]["grid_short_circuit_power"] = "s_sc_max_mva"
    again = capacitor_step_effect(network, state, settled, result, dispatch, config=cfg_controls, kernel=kernel)
    assert again["correction_pu"] == pytest.approx(-5.0 / 1016.0)
    cfg_controls["capacitor_step"]["grid_connected_correction"] = "none"
    plain = capacitor_step_effect(network, state, settled, result, dispatch, config=cfg_controls, kernel=kernel)
    assert plain["correction_pu"] == 0.0 and plain["dv_judged_pu"] == plain["dv_max_pu"]


def test_capacitor_step_off_grid_is_judged_as_solved(network, cfg_controls, kernel):
    dispatch = {"LOAD_I_IMPORTANT": -1.0}
    state = network.initial_state({**ONE_SIDE, **mini.ISLAND}, config=cfg_controls)
    result, settled, _ = solve_with_controls(network, state, dispatch, config=cfg_controls, kernel=kernel)
    effect = capacitor_step_effect(network, state, settled, result, dispatch, config=cfg_controls, kernel=kernel)
    assert effect["correction_pu"] == 0.0 and effect["dv_judged_pu"] == effect["dv_max_pu"]  # no grid: nothing to correct


def test_capacitor_enumeration_off_grid_with_the_converters_regulating_their_bus(network, cfg_controls, kernel):
    """The rule of the packaged configuration: the same choice, by the same objective.

    Load 10 + j4 MVA: without the step the two converters share 4.72 Mvar, with it they absorb 0.5 Mvar: it goes in.
    """
    cfg_controls = config_module.with_balancing_source(cfg_controls)  # the numbers below are those of one balancing source per island
    assert cfg_controls["controls"]["island_bess"] == "regulate_section_bus"
    state = network.initial_state({**ONE_SIDE, **mini.ISLAND}, config=cfg_controls)
    result, out, log = solve_with_controls(network, state, {"LOAD_I_IMPORTANT": -10.0}, config=cfg_controls, kernel=kernel)
    bess_q = lambda r: sum(abs(q) for s, (_, q) in r.source_pq.items() if s.startswith("BESS"))  # noqa: E731
    assert out.capacitors["CAP_LOAD_I"] is True and log.capacitor_changes == 1 and log.solves == 2
    assert bess_q(log.before) == pytest.approx(4.715, abs=1e-3) and bess_q(result) < 0.6
    assert result.bus_vm_pu["BUS_NEW_35_I"] == pytest.approx(1.0, abs=1e-9)

