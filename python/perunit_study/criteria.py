"""The pass/fail criteria of framework 5.1, each a function of one solved case.

Every limit comes from the configuration. A criterion returns a
:class:`~perunit_study.matrix.Verdict`; which criteria make up a judge is
the caller's choice (:data:`E2_CRITERIA` is the set of this stage).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from .config import level_key
from .matrix import Verdict
from .model import NetworkModel
from .solve import Result


@dataclass(frozen=True)
class Case:
    """What a criterion sees."""

    network: NetworkModel
    result: Result
    config: Mapping[str, Any]
    voltage_tier: str = "normal"  # a key of config["voltage"]
    short_circuit: Any = None  # the Ik max of the mode after the event (perunit_study.sc.ShortCircuit), if scanned
    capacitor_step: Mapping[str, Any] | None = None  # what one capacitor step does (control.capacitor_step_effect), if computed


Criterion = Callable[[Case], Verdict]


def _not_evaluated(name: str, why: str) -> Verdict:
    return Verdict(name, True, None, why, evaluated=False)


def interlock(case: Case) -> Verdict:
    """Split while grid connected; an island without a grid-forming source."""
    found = case.result.topology.violations
    return Verdict("interlock", not found, None, ";".join(found))


def power_flow(case: Case) -> Verdict:
    if not case.result.solved:
        return _not_evaluated("power_flow", "no power flow was run")
    return Verdict("power_flow", case.result.converged, None, "" if case.result.converged else "not converged")


def supply(case: Case) -> Verdict:
    """A critical load without supply; loads at a faulted bus do not count."""
    rule = case.config["supply"]
    topology = case.result.topology
    lost = []
    for load in rule["critical_loads"]:
        if load not in case.result.served:  # no demand in this section
            continue
        if rule["exclude_loads_on_faulted_bus"] and case.network.equipment[load].bus in topology.dead_buses:
            continue
        if not case.result.served[load]:
            lost.append(load)
    return Verdict("supply", not lost, None, ";".join(lost))


def grounding(case: Case) -> Verdict:
    """Earthing sources of the configured level (35 kV), framework 7.4.

    Grid connected: no earthing transformer may be in service. Islanded:
    every energized island with buses of that level has exactly the
    configured number in service. A part whose 35 kV was taken out of
    operation on purpose has no such bus and is not judged.
    """
    rule = case.config["grounding"]
    topology = case.result.topology
    level = float(rule["voltage_level_kv"])
    problems = []
    if topology.pcc != "ISLAND":
        in_service = sorted(z for i in topology.islands if i.energized for z in i.earthing_in_service)
        if len(in_service) > rule["grid_connected_max_in_service"]:
            problems.append("grid connected with " + ",".join(in_service))
    else:
        for island in topology.islands:
            if not island.energized or not any(case.network.vn_kv[b] == level for b in island.buses):
                continue
            n = len(island.earthing_in_service)
            if n != rule["island_in_service_per_island"]:
                problems.append(f"{n} in the island of {min(island.buses & case.network.station_buses)}")
    return Verdict("grounding", not problems, None, ";".join(problems))


def source_capacity(case: Case) -> Verdict:
    """Apparent power of the sources of the judged kinds against their rating."""
    rule = case.config["source_capacity"]
    if rule["applies_when"] == "island" and case.result.topology.pcc != "ISLAND":
        return _not_evaluated("source_capacity", "grid connected")
    if not case.result.converged:
        return _not_evaluated("source_capacity", "no solution")
    margin, who = math.inf, ""
    for source, (p, q) in case.result.source_pq.items():
        eq = case.network.equipment[source]
        if eq.kind in rule["judged_kinds"]:
            percent = 100.0 * math.hypot(p, q) / eq.sn_mva
            m = (float(rule["max_percent_of_sn"][eq.kind]) - percent) / 100.0  # each kind has its own limit
            if m < margin:
                margin, who = m, f"{source} {percent:.1f}%"
    if not who:
        return _not_evaluated("source_capacity", "no judged source in service")
    return Verdict("source_capacity", margin >= 0.0, margin, who)


def _loading(name: str, values: Mapping[str, float], limit: float, converged: bool) -> Verdict:
    if not converged:
        return _not_evaluated(name, "no solution")
    who = max(values, key=values.get, default="")
    worst = values.get(who, 0.0)
    return Verdict(name, worst <= limit, (limit - worst) / 100.0, f"{who} {worst:.1f}%" if who else "")


def line_loading(case: Case) -> Verdict:
    return _loading("line_loading", case.result.line_loading_percent, case.config["loading"]["line_max_percent"], case.result.converged)


def judged_transformers(config: Mapping[str, Any], loading: Mapping[str, float]) -> dict[str, float]:
    """The loading of the transformers the criterion judges: a list of IDs, or ``"all"``."""
    judged = config["loading"]["judged_transformers"]
    return dict(loading) if judged == "all" else {t: v for t, v in loading.items() if t in set(judged)}


def trafo_loading(case: Case) -> Verdict:
    """Loading of the judged transformers; after a contingency the named ones may run at their short-time limit."""
    if not case.result.converged:
        return _not_evaluated("trafo_loading", "no solution")
    rule = case.config["loading"]
    relaxed = set(rule["trafo_post_contingency"]["transformers"]) if case.result.topology.after_contingency else set()
    margin, who = math.inf, ""
    for t, loading in judged_transformers(case.config, case.result.trafo_loading_percent).items():
        limit = float(rule["trafo_post_contingency"]["max_percent"] if t in relaxed else rule["trafo_max_percent"])
        m = (limit - loading) / 100.0
        if m < margin:
            margin, who = m, f"{t} {loading:.1f}%" + (f" of {limit:g}%" if t in relaxed else "")
    if not who:
        return Verdict("trafo_loading", True, float(rule["trafo_max_percent"]) / 100.0, "")  # nothing carries current
    return Verdict("trafo_loading", margin >= 0.0, margin, who)


def voltage_judged(network: NetworkModel, bus: str, config: Mapping[str, Any]) -> bool:
    """Whether the voltage criterion judges a bus: its level, and with ``station_buses`` only the station's own buses."""
    rule = config["voltage"]
    if network.vn_kv[bus] not in {float(v) for v in rule["judged_levels_kv"]} or bus in network.grid_buses:
        return False
    return rule["judged_buses"] == "all" or bus in network.station_buses


def voltage(case: Case) -> Verdict:
    """Bus voltages of the judged buses against the band of the case's tier."""
    if not case.result.converged:
        return _not_evaluated("voltage", "no solution")
    rule = case.config["voltage"]
    bands = rule[case.voltage_tier]
    margin, who = math.inf, ""
    for bus, vm in case.result.bus_vm_pu.items():
        vn = case.network.vn_kv[bus]
        if not voltage_judged(case.network, bus, case.config):
            continue
        band = bands[level_key(vn)]
        deviation = vm - 1.0
        m = min(band["upper"] - deviation, deviation - band["lower"])
        if m < margin:
            margin, who = m, f"{bus} {vm:.4f} p.u."
    if not who:
        return _not_evaluated("voltage", "no judged bus is energized")
    return Verdict("voltage", margin >= 0.0, margin, f"{case.voltage_tier}: {who}")


def short_circuit(case: Case) -> Verdict:
    """Ik max of the mode after the event against the rated current of the level."""
    from . import sc

    return sc.verdict(case.network, case.short_circuit, case.config)


def peak_current(case: Case) -> Verdict:
    """The peak current of the mode after the event against the rated peak withstand current of the level."""
    from . import sc

    return sc.peak_verdict(case.network, case.short_circuit, case.config)


def capacitor_step(case: Case) -> Verdict:
    """The largest voltage change when one capacitor group is switched, against the limit (framework 5.1).

    Grid connected the corrected change is judged: the solved one plus what
    the grid, an ideal source in the power flow, would have added
    (:func:`perunit_study.control.capacitor_step_effect`). A step whose
    power flow has no solution is recorded, not judged.
    """
    effect = case.capacitor_step
    if effect is None or effect["dv_judged_pu"] is None:
        return _not_evaluated("capacitor_step", "no capacitor step")
    limit = float(case.config["capacitor_step"]["max_abs_dv_pu"])
    worst = abs(effect["dv_judged_pu"])
    return Verdict("capacitor_step", worst <= limit, limit - worst, f"{effect['dv_judged_step']} {effect['dv_judged_pu']:+.4f} p.u.")


def pcc_reactive_limit(p_mw: float, config: Mapping[str, Any]) -> float:
    """The reactive power in Mvar that may be drawn at the PCC for the power factor target."""
    pf = float(config["pcc_power_factor_min"]["value"])
    return abs(p_mw) * math.tan(math.acos(pf))


def pcc_power_factor(case: Case) -> Verdict:
    """Reactive power drawn from the grid against what the power factor target allows (framework 5.1).

    Judged grid connected with a solution: the sum over the grids in
    service. Reactive power sent back is not judged. There is no margin:
    the storage converters bring the PCC to the limit, not beyond it.
    """
    rule = case.config["pcc_power_factor_min"]
    if not rule["judged"]:
        return _not_evaluated("pcc_power_factor", "recorded only")
    if case.result.topology.pcc == "ISLAND" or not case.result.grid_pq:
        return _not_evaluated("pcc_power_factor", "off grid")
    if not case.result.converged:
        return _not_evaluated("pcc_power_factor", "no solution")
    p = sum(p for p, _ in case.result.grid_pq.values())
    q = sum(q for _, q in case.result.grid_pq.values())
    limit = pcc_reactive_limit(p, case.config)
    return Verdict("pcc_power_factor", q <= limit + float(rule["tolerance_mvar"]), None, f"P {p:+.3f} MW, Q {q:+.3f} Mvar, allowed {limit:.3f} Mvar")


E2_CRITERIA: Sequence[Criterion] = (interlock, power_flow, supply, grounding, source_capacity, line_loading, trafo_loading, voltage)
CONTROL_CRITERIA: Sequence[Criterion] = (short_circuit, peak_current, capacitor_step, pcc_power_factor)  # what E3 adds; the baseline of E2 lacks them
E3_CRITERIA: Sequence[Criterion] = (*E2_CRITERIA, *CONTROL_CRITERIA)
ADDED_BY_E3 = tuple(c.__name__ for c in CONTROL_CRITERIA)


def judge(case: Case, criteria: Sequence[Criterion] = E2_CRITERIA) -> list[Verdict]:
    return [criterion(case) for criterion in criteria]
