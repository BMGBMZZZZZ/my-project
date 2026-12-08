"""Ik max scan: mode x network after the event, not times the sections (framework 4.3).

The highest three-phase short-circuit current at every 35 kV and 10 kV bus
by the equivalent voltage source of IEC 60909-0:2016, which does not depend
on the dispatch. What is in service is a configuration matter
(``short_circuit.sources``): every converter, as a current source of ``k``
times its rated current (framework 7.1); every motor; the grid at its
highest short-circuit power; the generators only off grid.

A part of the network that is fed by converters alone has no voltage source
for the method to work with. That is the iteration of framework 7.2, which
needs the kernel stage K4; such a part is not evaluated here.
"""

from __future__ import annotations

import csv
import itertools
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from .inputs import Mode
from .kernel import Kernel
from .matrix import Cell, Matrix, Verdict, cell_from_verdicts
from .model import NetworkModel
from .solve import Result, _scenario
from .state import State
from .topology import Contingency, analyse


ONE_PER_ISLAND = "one_per_island_envelope"


@dataclass
class ShortCircuit:
    """Ik max of one mode after one event."""

    violations: list[str] = field(default_factory=list)  # the combination is not allowed: nothing computed
    ik_ka: dict[str, float] = field(default_factory=dict)  # judged buses in parts with a voltage source
    not_evaluated: list[str] = field(default_factory=list)  # judged buses fed by converters alone
    converter_bound_ka: dict[str, float] = field(default_factory=dict)  # for those: sum of k x rated current


def sources_in_service(network: NetworkModel, pcc: str, config: Mapping[str, Any]) -> dict[str, float]:
    """A dispatch that puts in service what the configuration wants for the highest currents."""
    rule = config["short_circuit"]["sources"]
    wanted = {"converters": rule["converters"], "motors": rule["motors"], "generators": rule["generators_island" if pcc == "ISLAND" else "generators_grid_connected"]}
    for what, value in wanted.items():
        if value not in ("all_in_service", "out") and (what, value) != ("generators", ONE_PER_ISLAND):
            raise ValueError(f"short_circuit.sources: {what} are 'all_in_service' or 'out', not {value!r}")
    on = {what: value == "all_in_service" for what, value in wanted.items()}  # one per island: none here, ik_max adds them
    dispatch = {eq.id: float(on["converters"]) for eq in network.of_kind("bess", "pv")}
    dispatch.update({eq.id: float(on["generators"]) for eq in network.of_kind("generator")})
    for eq in network.of_kind("motor"):
        item = network.items[eq.id]
        dispatch[eq.id] = -item["pn_mech_mw"] / (item["efficiency_percent"] / 100.0) if on["motors"] else 0.0
    return dispatch


def ik_max(network: NetworkModel, state: State, event: Contingency, *, config: Mapping[str, Any], kernel: Kernel) -> ShortCircuit:
    """Ik max of one mode after one event.

    With one generator per island (two are not run in parallel) either may
    be the one that runs: every choice is computed and the highest current
    of each bus is kept.
    """
    pcc = network.pcc_mode(state.switches)
    dispatch = sources_in_service(network, pcc, config)
    rule = config["short_circuit"]["sources"]["generators_island" if pcc == "ISLAND" else "generators_grid_connected"]
    if rule != ONE_PER_ISLAND:
        return _ik_max(network, state, event, dispatch, config, kernel)
    topology = analyse(network, state.switches, dispatch, event, config)  # no generator runs: the islands as the switches make them
    if topology.violations:
        return ShortCircuit(violations=list(topology.violations))
    dead = set(event.dead_buses)
    choices = [[g for g in island.generators if network.equipment[g].bus not in dead] for island in topology.islands]
    out: ShortCircuit | None = None
    for chosen in itertools.product(*[c for c in choices if c]):
        found = _ik_max(network, state, event, {**dispatch, **{g: 1.0 for g in chosen}}, config, kernel)
        if out is None:
            out = found
            continue
        out.violations = sorted(set(out.violations) | set(found.violations))
        for bus, value in found.ik_ka.items():
            out.ik_ka[bus] = max(value, out.ik_ka.get(bus, value))
        out.not_evaluated = sorted(set(out.not_evaluated) & set(found.not_evaluated))
        out.converter_bound_ka = {b: v for b, v in out.converter_bound_ka.items() if b in out.not_evaluated}
    return out


def _ik_max(network: NetworkModel, state: State, event: Contingency, dispatch: Mapping[str, float], config: Mapping[str, Any], kernel: Kernel) -> ShortCircuit:
    topology = analyse(network, state.switches, dispatch, event, config)
    if topology.violations:
        return ShortCircuit(violations=list(topology.violations))
    scenario = _scenario(network, topology, state, dispatch, {**config, "controls": {**config["controls"], "enabled": False}}, Result(topology, False, False))
    # in a short circuit every converter is a current source, whatever it is in the power flow;
    # what the configuration takes out stays out, the balancing source of an island included
    for eq in network.of_kind("bess", "pv", "generator"):
        if scenario["sources"][eq.id]["mode"] == "off":
            continue
        if dispatch[eq.id] == 0.0:
            scenario["sources"][eq.id] = {"mode": "off"}
        elif eq.kind != "generator":
            scenario["sources"][eq.id] = {"mode": "pq", "p_mw": 0.0, "q_mvar": 0.0}
    levels = {float(v) for v in config["short_circuit"]["ik_max_ka"]}
    # a sensitivity parameter, not a model: every converter feeds k x factor times its rated current (1.0: the arithmetic sum)
    factor = float(config["converter_short_circuit"]["contribution_factor"])
    out = ShortCircuit()
    with_source: set[str] = set()
    for island in topology.islands:
        if not island.energized:
            continue
        generators = [g for g in island.generators if scenario["sources"][g]["mode"] != "off"]
        judged = sorted(b for b in island.buses if network.vn_kv[b] in levels and b not in network.grid_buses and b not in topology.intentionally_dead)
        if island.grids or generators:
            with_source |= island.buses
            continue
        # converters alone: no voltage source, the method does not apply (framework 7.2, K4)
        out.not_evaluated += judged
        for bus in judged:
            total_mva = sum(
                float(network.items[eq.id]["sc_reference"]["current_multiple_pu"]) * eq.sn_mva
                for eq in network.of_kind("bess", "pv") if eq.bus in island.buses and scenario["sources"][eq.id]["mode"] != "off"
            )
            out.converter_bound_ka[bus] = total_mva / (math.sqrt(3.0) * network.vn_kv[bus]) * factor
        for eq in network.of_kind("bess", "pv"):
            if eq.bus in island.buses:
                scenario["sources"][eq.id] = {"mode": "off"}
    if not with_source:
        return out
    net = kernel.realise(network.data, scenario, topology.out_of_service)
    # the rated voltage of the generators only enters the short circuit; the network is a cached one, so both ways are set
    # the resistance is held in ohms, so it follows the square of the voltage: the per-unit value stays what the data give
    as_built = net.tr4_metadata.setdefault("generators_as_built", (net.gen["vn_kv"].copy(), net.gen["rdss_ohm"].copy()))
    rated = config["short_circuit"]["generator_vn_kv"]
    net.gen["vn_kv"] = as_built[0] if rated == "network" else float(rated)
    net.gen["rdss_ohm"] = as_built[1] * (net.gen["vn_kv"] / as_built[0]) ** 2
    # the subtransient reactance, in per unit of the machine's own rating: the value required of the generators, or the file's
    xdss_as_built = net.tr4_metadata.setdefault("generator_xdss_as_built", net.gen["xdss_pu"].copy())
    xdss = config["short_circuit"]["generator_xdss_pu"]
    net.gen["xdss_pu"] = xdss_as_built if xdss == "network" else float(xdss)
    net.sgen["k"] = net.tr4_metadata.setdefault("converter_k_as_built", net.sgen["k"].copy()) * factor
    kernel.short_circuit(net, case=config["short_circuit"]["case"])
    ikss = net.res_bus_sc["ikss_ka"]
    for bus, index in net.tr4_metadata["ac_bus_indices"].items():
        if bus in with_source and network.vn_kv[bus] in levels and bus not in network.grid_buses and bus not in topology.intentionally_dead:
            value = float(ikss.at[index])
            if value == value:
                out.ik_ka[bus] = value
    return out


def verdict(network: NetworkModel, found: ShortCircuit | None, config: Mapping[str, Any]) -> Verdict:
    """Ik max against the rated short-circuit current of the level (framework 5.1)."""
    if found is None:
        return Verdict("short_circuit", True, None, "no scan", evaluated=False)
    if found.violations:
        return Verdict("short_circuit", True, None, "combination not allowed", evaluated=False)
    limits = {float(k): float(v) for k, v in config["short_circuit"]["ik_max_ka"].items()}
    margin, who = math.inf, ""
    for bus, ik in found.ik_ka.items():
        limit = limits[network.vn_kv[bus]]
        m = (limit - ik) / limit
        if m < margin:
            margin, who = m, f"{bus} {ik:.2f} kA"
    note = f"; converter-fed, needs K4: {len(found.not_evaluated)} buses" if found.not_evaluated else ""
    if not who:
        return Verdict("short_circuit", True, None, "converter-fed only, needs K4", evaluated=False)
    return Verdict("short_circuit", margin >= 0.0, margin, who + note)


def scan(network: NetworkModel, modes: Sequence[Mode], events: Sequence[Contingency], *, config: Mapping[str, Any], kernel: Kernel) -> dict[tuple[str, str], ShortCircuit]:
    """Ik max for every mode and event, by (mode ID, event ID)."""
    return {
        (mode.id, event.id): ik_max(network, network.initial_state(mode.switches, config=config), event, config=config, kernel=kernel)
        for mode in modes for event in events
    }


def as_matrix(network: NetworkModel, modes: Sequence[Mode], events: Sequence[Contingency], found: Mapping[tuple[str, str], ShortCircuit], config: Mapping[str, Any]) -> Matrix[Contingency, Mode]:
    """The scan in the generic structure: rows are events, columns are modes (framework 8.4)."""

    def judge(event: Contingency, mode: Mode) -> Cell:
        item = found[(mode.id, event.id)]
        interlock = Verdict("interlock", not item.violations, None, ";".join(item.violations))
        worst = max(item.ik_ka.items(), key=lambda kv: kv[1] / float(config["short_circuit"]["ik_max_ka"][_level(network.vn_kv[kv[0]])]), default=(None, None))
        by_level = {level: max((v for b, v in item.ik_ka.items() if network.vn_kv[b] == float(level)), default=None) for level in config["short_circuit"]["ik_max_ka"]}
        record = {f"ik_max_{level}kv_ka": by_level[level] for level in by_level}
        record.update({"worst_bus": worst[0] or "", "not_evaluated_buses": len(item.not_evaluated),
                       "converter_bound_ka": max(item.converter_bound_ka.values(), default=None)})
        return cell_from_verdicts([interlock, verdict(network, item, config)], config["binding_order"], record)

    return Matrix(list(events), list(modes), judge, key=lambda item: item.id)


def _level(vn_kv: float) -> str:
    return str(int(vn_kv)) if float(vn_kv).is_integer() else str(vn_kv)


def write(matrix: Matrix[Contingency, Mode], path: str | Path) -> None:
    """One row per (event, mode): pass or fail, margin, highest current per level."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    keys: list[str] = []
    for cell in matrix.cells.values():
        keys = list(cell.record)
        break
    with open(path, "w", encoding="utf-8", newline="") as stream:
        out = csv.writer(stream, lineterminator="\n")
        out.writerow(["event", "mode", "pcc", "passed", "binding", "margin", "detail", *keys])
        for event in matrix.rows:
            for mode in matrix.columns:
                cell = matrix.cell(event, mode)
                detail = next((v.detail for v in cell.verdicts if v.criterion == (cell.binding or "short_circuit")), "")
                out.writerow([event.id, mode.id, mode.pcc, int(cell.passed), cell.binding or "", "" if cell.margin is None else f"{cell.margin:.6f}", detail,
                              *["" if cell.record[k] is None else (f"{cell.record[k]:.4f}" if isinstance(cell.record[k], float) else cell.record[k]) for k in keys]])
