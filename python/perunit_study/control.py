"""The control loops around a solve: capacitors first, tap changers second (framework 6.2 to 6.4).

A controller reads a result and changes the state: capacitor steps and tap
positions. The solve itself controls nothing, so the same solve serves a
scan (every case from the initial state) and, later, a time series.

Capacitors, grid connected: steps go in while the reactive power drawn at
the PCC is above what the power factor target allows, and a step that would
send reactive power back to the grid is not taken. What they leave, the
grid-connected storage converters feed in, up to the target and no further
(``controls.grid_bess``). Capacitors, off grid:
every combination is solved, and of those that keep the voltages within
their band the one with the least reactive power from the storage converters
is taken; an enumeration cannot oscillate. Tap changers: the 10 kV voltage
is brought into a dead band around its target, one step at a time, both
transformers together when they run in parallel, not at all while a
generator forms the 10 kV.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field
from typing import Any, Mapping

from . import criteria
from .kernel import Kernel
from .model import NetworkModel
from .solve import Result, share, solve
from .state import State
from .topology import NO_EVENT, Contingency


@dataclass
class ControlLog:
    """What the control loops did to one case."""

    before: Result  # the solve from the input state, before any control
    rounds: int = 0
    converged: bool = True  # False if the loops still wanted to act when the rounds ran out
    solves: int = 1
    capacitor_changes: int = 0
    tap_changes: int = 0
    converter_q_changes: int = 0  # power flows that moved the reactive power of grid-connected storage converters
    # what another range of the tap changers would change (see e3.tap_range): nothing, unless one of these says so
    tap_abs_max: int = 0  # the furthest position any tap changer was at or was tried at, in steps from the rated one
    tap_rounds_max: int = 0  # the most passes one run of the tap control took; the range bounds them
    tap_blocked: bool = False  # a step was wanted that the range does not have, or the passes the range allows ran out
    notes: list[str] = field(default_factory=list)


def solve_with_controls(
    network: NetworkModel,
    state: State,
    dispatch_mw: Mapping[str, float],
    contingency: Contingency = NO_EVENT,
    *,
    config: Mapping[str, Any],
    kernel: Kernel,
    voltage_tier: str = "normal",
) -> tuple[Result, State, ControlLog]:
    """Solve a case, let the controllers act until they rest, and return the last solve.

    The switch positions of the input state are kept for every solve, so the
    automatic actions are found afresh each time; the state that comes back
    holds the taps and capacitor steps the controllers settled on.
    """

    def run(candidate: State) -> tuple[Result, State]:
        log.solves += 1
        return solve(network, candidate, dispatch_mw, contingency, config=config, kernel=kernel)

    result, out = solve(network, state, dispatch_mw, contingency, config=config, kernel=kernel)
    log = ControlLog(before=result)
    if not config["controls"]["enabled"] or not result.solved:
        return result, out, log

    current = state
    seen = {_key(current)}
    for _ in range(int(config["controls"]["max_rounds"])):
        log.rounds += 1
        current, result, out = _capacitors(network, current, result, out, run, config, voltage_tier, log)
        taps_before = dict(current.taps)
        current, result, out = _taps(network, current, result, out, run, config, log)
        if dict(current.taps) == taps_before:
            return result, out, log  # the capacitors are settled for these taps, and the taps rest
        if _key(current) in seen:
            break  # capacitors and taps chase each other
        seen.add(_key(current))
    log.converged = False
    log.notes.append("the control loops did not come to rest")
    return result, out, log


def _key(state: State) -> tuple:
    return tuple(sorted(state.capacitors.items())), tuple(sorted(state.taps.items()))


# --- capacitors -------------------------------------------------------------

def _with_capacitors(state: State, capacitors: Mapping[str, bool]) -> State:
    return State(dict(state.taps), {**state.capacitors, **capacitors}, dict(state.switches), dict(state.converter_q))


def _capacitors(network, state, result, out, run, config, tier, log):
    rule = config["capacitor_control"]
    if not result.converged and result.topology.pcc != "ISLAND":
        return state, result, out
    if result.topology.pcc != "ISLAND":
        if state.converter_q:
            # the capacitors are the base compensation: they are settled with the storage converters at no reactive power
            trial = _with_converter_q(state, {})
            r, o = run(trial)
            if not r.converged:
                return state, result, out
            state, result, out = trial, r, o
        if rule["grid_connected"] != "none":
            state, result, out = _capacitors_grid(network, state, result, out, run, config, log)
        return _bess_grid(network, state, result, out, run, config, log)
    if rule["island"] == "none":
        return state, result, out
    return _capacitors_island(network, state, result, out, run, config, tier, log)


pcc_reactive_limit = criteria.pcc_reactive_limit


def _exchange(r: Result) -> tuple[float, float]:
    """Active and reactive power drawn from the grids in service."""
    return sum(p for p, _ in r.grid_pq.values()), sum(q for _, q in r.grid_pq.values())


def _with_converter_q(state: State, converter_q: Mapping[str, float]) -> State:
    return State(dict(state.taps), dict(state.capacitors), dict(state.switches), dict(converter_q))


def grid_bess(network: NetworkModel, result: Result) -> list[str]:
    """The storage converters that can feed reactive power to the grid-connected part: energized, switch closed."""
    topology = result.topology
    found = []
    for eq in network.of_kind("bess"):
        if not topology.energized(eq.bus) or (eq.switch is not None and not topology.switches[eq.switch]):
            continue
        island = topology.island_of(eq.bus)
        if island is not None and island.reference and island.reference[0] == "grid":
            found.append(eq.id)
    return sorted(found)


def _bess_grid(network, state, result, out, run, config, log):
    """Storage converters make up what the capacitors leave: reactive power up to the power factor target, no further.

    The total is moved by what the PCC draws beyond (or below) the allowed
    reactive power and shared in proportion to the ratings, each converter
    within its limits; it ends when the PCC is at the limit, when no
    converter is needed, or when all are at their limit.
    """
    rule = config["controls"]["grid_bess_compensation"]
    if config["controls"]["grid_bess"] == "none" or not result.converged:
        return state, result, out
    members = grid_bess(network, result)
    sn = {m: network.equipment[m].sn_mva for m in members}
    limits = {m: (float(rule["q_min_mvar"]), float(network.items[m]["q_max_mvar_source"])) for m in members}
    low, high = sum(a for a, _ in limits.values()), sum(b for _, b in limits.values())
    tolerance = float(rule["tolerance_mvar"])
    total = sum(state.converter_q.values())
    for _ in range(int(rule["max_iterations"])):
        p, q = _exchange(result)
        excess = q - pcc_reactive_limit(p, config)
        if abs(excess) <= tolerance or (excess < 0.0 and total <= low) or (excess > 0.0 and total >= high):
            break
        total = min(max(total + excess, low), high)
        split, _, _ = share(total, members, sn, limits, None)
        trial = _with_converter_q(state, {m: v for m, v in split.items() if v != 0.0})
        r, o = run(trial)
        if not r.converged:
            break
        state, result, out = trial, r, o
        log.converter_q_changes += 1
    p, q = _exchange(result)
    if q - pcc_reactive_limit(p, config) > float(config["pcc_power_factor_min"]["tolerance_mvar"]):
        log.notes.append("storage converters at their reactive limit" if members else "no storage converter for reactive power")
    return state, result, out


def _capacitors_grid(network, state, result, out, run, config, log):
    exchange = _exchange

    def by_voltage(ids, r, lowest_first):
        # voltages the same to nine decimals are the same: the name decides, not the last bits of the solver
        return sorted(ids, key=lambda c: (round(r.bus_vm_pu[network.equipment[c].bus], 9) * (1 if lowest_first else -1), c))

    allow_reverse = bool(config["pcc_power_factor_min"]["allow_reverse_reactive_power"])
    # the tolerance of the criterion: within it of the limit, or of no exchange, no step is wanted
    tolerance = float(config["pcc_power_factor_min"]["tolerance_mvar"])
    for _ in range(2 * len(result.capacitors_available) + 1):
        p, q = exchange(result)
        on = [c for c in result.capacitors_available if state.capacitors.get(c)]
        off = [c for c in result.capacitors_available if not state.capacitors.get(c)]
        if q < -tolerance and on and not allow_reverse:
            trial = _with_capacitors(state, {by_voltage(on, result, False)[0]: False})  # highest voltage first out
            r, o = run(trial)
            if not r.converged:
                break
            state, result, out = trial, r, o
            log.capacitor_changes += 1
            continue
        if q > pcc_reactive_limit(p, config) + tolerance and off:
            trial = _with_capacitors(state, {by_voltage(off, result, True)[0]: True})  # lowest voltage first in
            r, o = run(trial)
            if not r.converged or (exchange(r)[1] < -tolerance and not allow_reverse):
                break  # the step would send reactive power back: it is not taken
            state, result, out = trial, r, o
            log.capacitor_changes += 1
            continue
        break
    return state, result, out


def _capacitors_island(network, state, result, out, run, config, tier, log):
    available = result.capacitors_available
    if not available:
        return state, result, out
    start = tuple(bool(state.capacitors.get(c)) for c in available)
    found = []  # (feasible first, objective, steps in, pattern), with what was solved
    for pattern in itertools.product((False, True), repeat=len(available)):
        if pattern == start:
            trial, r, o = state, result, out
        else:
            trial = _with_capacitors(state, dict(zip(available, pattern)))
            r, o = run(trial)
        if not r.converged:
            continue
        verdict = criteria.voltage(criteria.Case(network, r, config, tier))
        bess_q = sum(abs(q) for s, (_, q) in r.source_pq.items() if network.equipment[s].kind == "bess")
        feasible = verdict.passed
        key = (0, round(bess_q, 9), sum(pattern), pattern) if feasible else (1, -round(verdict.margin or 0.0, 12), sum(pattern), pattern)
        found.append((key, trial, r, o))
    if not found:
        return state, result, out
    key, trial, r, o = min(found, key=lambda item: item[0])
    if key[0] == 1:
        log.notes.append("no capacitor combination keeps the voltages within the band")
    if key[3] != start:
        log.capacitor_changes += sum(a != b for a, b in zip(key[3], start))
    return trial, r, o


# --- tap changers -----------------------------------------------------------

def tap_groups(network: NetworkModel, result: Result, config: Mapping[str, Any]) -> list[list[str]]:
    """The controlled transformers that act, those in parallel in one group."""
    rule = config["tap_control"]
    topology = result.topology
    acting = []
    for t in rule["transformers"]:
        if t not in network.branches or t in topology.out_of_service or t not in result.trafo_loading_percent:
            continue
        island = topology.island_of(network.branches[t].b)
        if island is None or not island.energized:
            continue
        if rule["block_when_10kv_formed_by_generator"] and island.reference[0] == "generator":
            continue
        acting.append(t)
    tie = network.ties.get("load_10")
    joined = tie is not None and (tie in network.removed_switches or bool(topology.switches.get(tie)))
    if len(acting) == 2 and joined:
        return [acting]
    return [[t] for t in acting]


def _taps(network, state, result, out, run, config, log):
    rule = config["tap_control"]
    if not result.converged:
        return state, result, out
    target, band, limit = float(rule["target_vm_pu"]), float(rule["deadband_pu"]), int(rule["steps_each_side"])

    def deviation(r: Result, group: list[str]) -> float:
        return sum(r.bus_vm_pu[network.branches[t].b] for t in group) / len(group) - target

    seen = {tuple(sorted(state.taps.items()))}
    log.tap_abs_max = max([log.tap_abs_max] + [abs(v) for v in state.taps.values()])
    for passes in range(1, 2 * limit * len(rule["transformers"]) + 2):
        log.tap_rounds_max = max(log.tap_rounds_max, passes)
        taps = dict(state.taps)
        for group in tap_groups(network, result, config):
            d = deviation(result, group)
            # the changer is on the high-voltage side: a lower position raises the 10 kV voltage
            step = -1 if d < -band else 1 if d > band else 0
            if step and all(-limit <= taps[t] + step <= limit for t in group):
                for t in group:
                    taps[t] += step
            elif step:
                log.tap_blocked = True
        if taps == dict(state.taps):
            break
        log.tap_abs_max = max([log.tap_abs_max] + [abs(v) for v in taps.values()])  # tried, whether it is kept or not
        trial = State(taps, dict(state.capacitors), dict(state.switches), dict(state.converter_q))
        key = tuple(sorted(taps.items()))
        r, o = run(trial)
        if not r.converged:
            break
        if key in seen:  # hunting between two positions: keep the one that is closer to the target
            log.notes.append("tap changer between two positions")
            worst = lambda res: max((abs(deviation(res, g)) for g in tap_groups(network, res, config)), default=0.0)  # noqa: E731
            if worst(r) < worst(result):
                state, result, out = trial, r, o
            break
        seen.add(key)
        log.tap_changes += sum(abs(taps[t] - state.taps[t]) for t in taps)
        state, result, out = trial, r, o
    else:
        log.tap_blocked = True  # every pass moved a tap: a wider range has more passes
    return state, result, out


# --- recorded, not judged: what one capacitor step does to the voltages -------

def capacitor_step_effect(
    network: NetworkModel, state: State, settled: State, result: Result, dispatch_mw: Mapping[str, float],
    contingency: Contingency = NO_EVENT, *, config: Mapping[str, Any], kernel: Kernel,
) -> dict[str, Any] | None:
    """The voltage change when one capacitor group is switched, from the state the controls settled on (framework 5.2).

    Each group connected to an energized bus is switched once, in if it is
    out and out if it is in; taps and the other groups stay as they are, and
    the case is solved again. ``state`` is the input state of the case (its
    switch positions are kept, as in the control loop), ``settled`` the
    state the controls left. The change is the voltage after the step minus
    the voltage before it, in per unit of the rated voltage, at the buses of
    the recorded levels. Off grid the grid-forming sources hold their
    terminal voltages in the solve after the step, so this is the change
    once they have answered, not the instant of switching.

    Grid connected the grid is an ideal source in the power flow, so the
    solved change lacks what the grid's own impedance adds. The corrected
    change adds the step's rated reactive power over the lowest
    short-circuit power of the grid in service, with the sign of the step
    (in: up, out: down), the same at every bus (``capacitor_step.grid_connected_correction``).
    The judged change is the corrected one where a grid is in service and
    the solved one off grid.

    Returns ``None`` where nothing is recorded (rule off, no solution, no
    group connected), else the steps, the largest change at a group's own
    bus and the largest change anywhere, and the number of power flows.
    """
    rule = config["capacitor_step"]
    if not rule["enabled"] or not result.converged or not result.capacitors_available:
        return None
    if rule["applies_when"] == "island" and result.topology.pcc != "ISLAND":
        return None
    levels = {float(x) for x in rule["recorded_levels_kv"]}
    grids = [network.grids[g] for g in result.grid_pq]
    s_grid = sum(float(g[rule["grid_short_circuit_power"]]) for g in grids)
    steps = []
    for capacitor in result.capacitors_available:
        was_in = bool(settled.capacitors.get(capacitor))
        trial = State(dict(settled.taps), {**settled.capacitors, capacitor: not was_in}, dict(state.switches), dict(settled.converter_q))
        after, _ = solve(network, trial, dispatch_mw, contingency, config=config, kernel=kernel)
        step = {"capacitor": capacitor, "direction": "out" if was_in else "in", "bus": network.equipment[capacitor].bus, "converged": after.converged}
        # what the grid's impedance adds to the change at every bus; nothing off grid
        correction = 0.0
        if grids and rule["grid_connected_correction"] == "q_step_over_grid_short_circuit_power":
            correction = (-1.0 if was_in else 1.0) * float(network.items[capacitor]["q_mvar_injected"]) / s_grid
        step["correction_pu"] = correction
        if after.converged:
            change = {b: after.bus_vm_pu[b] - v for b, v in result.bus_vm_pu.items()
                      if b in after.bus_vm_pu and network.vn_kv[b] in levels and b not in network.grid_buses}
            where = max(sorted(change), key=lambda b: abs(change[b]), default=None)
            step.update({"dv_own_bus_pu": change.get(step["bus"]), "dv_max_pu": None if where is None else change[where], "dv_max_bus": where or ""})
            judged = max(sorted(change), key=lambda b: abs(change[b] + correction), default=None)
            step.update({"dv_judged_pu": None if judged is None else change[judged] + correction, "dv_judged_bus": judged or ""})
        steps.append(step)
    solved = [s for s in steps if s["converged"] and s["dv_max_pu"] is not None]
    worst = max(solved, key=lambda s: abs(s["dv_max_pu"]), default=None)
    binding = max(solved, key=lambda s: abs(s["dv_judged_pu"]), default=None)
    own = max((s for s in solved if s["dv_own_bus_pu"] is not None), key=lambda s: abs(s["dv_own_bus_pu"]), default=None)
    return {
        "steps": steps, "solves": len(steps), "not_converged": sum(not s["converged"] for s in steps),
        "dv_max_pu": None if worst is None else worst["dv_max_pu"],
        "dv_max_step": "" if worst is None else f"{worst['capacitor']}:{worst['direction']}@{worst['dv_max_bus']}",
        "dv_judged_pu": None if binding is None else binding["dv_judged_pu"],
        "dv_judged_step": "" if binding is None else f"{binding['capacitor']}:{binding['direction']}@{binding['dv_judged_bus']}",
        "correction_pu": None if binding is None else binding["correction_pu"],
        "dv_own_bus_max_pu": None if own is None else own["dv_own_bus_pu"],
        "dv_own_bus_max_step": "" if own is None else f"{own['capacitor']}:{own['direction']}",
    }
