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
    """Apparent power of the grid-forming sources against their rating."""
    rule = case.config["source_capacity"]
    if rule["applies_when"] == "island" and case.result.topology.pcc != "ISLAND":
        return _not_evaluated("source_capacity", "grid connected")
    if not case.result.converged:
        return _not_evaluated("source_capacity", "no solution")
    worst, who = 0.0, ""
    for source, (p, q) in case.result.source_pq.items():
        eq = case.network.equipment[source]
        if eq.kind in rule["judged_kinds"]:
            percent = 100.0 * math.hypot(p, q) / eq.sn_mva
            if percent > worst:
                worst, who = percent, source
    limit = rule["max_percent_of_sn"]
    return Verdict("source_capacity", worst <= limit, (limit - worst) / 100.0, f"{who} {worst:.1f}%" if who else "")


def _loading(name: str, values: Mapping[str, float], limit: float, converged: bool) -> Verdict:
    if not converged:
        return _not_evaluated(name, "no solution")
    who = max(values, key=values.get, default="")
    worst = values.get(who, 0.0)
    return Verdict(name, worst <= limit, (limit - worst) / 100.0, f"{who} {worst:.1f}%" if who else "")


def line_loading(case: Case) -> Verdict:
    return _loading("line_loading", case.result.line_loading_percent, case.config["loading"]["line_max_percent"], case.result.converged)


def trafo_loading(case: Case) -> Verdict:
    judged = set(case.config["loading"]["judged_transformers"])
    values = {t: v for t, v in case.result.trafo_loading_percent.items() if t in judged}
    return _loading("trafo_loading", values, case.config["loading"]["trafo_max_percent"], case.result.converged)


def voltage(case: Case) -> Verdict:
    """Bus voltages of the judged levels against the band of the case's tier."""
    if not case.result.converged:
        return _not_evaluated("voltage", "no solution")
    rule = case.config["voltage"]
    bands = rule[case.voltage_tier]
    levels = {float(v) for v in rule["judged_levels_kv"]}
    margin, who = math.inf, ""
    for bus, vm in case.result.bus_vm_pu.items():
        vn = case.network.vn_kv[bus]
        if vn not in levels or bus in case.network.grid_buses:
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


E2_CRITERIA: Sequence[Criterion] = (interlock, power_flow, supply, grounding, source_capacity, line_loading, trafo_loading, voltage)
E3_CRITERIA: Sequence[Criterion] = (*E2_CRITERIA, short_circuit)


def judge(case: Case, criteria: Sequence[Criterion] = E2_CRITERIA) -> list[Verdict]:
    return [criterion(case) for criterion in criteria]
