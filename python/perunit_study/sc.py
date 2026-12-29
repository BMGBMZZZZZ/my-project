"""Ik max scan: mode x network after the event, not times the sections (framework 4.3).

The highest three-phase short-circuit current at every 35 kV and 10 kV bus
by the equivalent voltage source of IEC 60909-0:2016, which does not depend
on the dispatch. What is in service is a configuration matter
(``short_circuit.sources``): every converter, as a current source of ``k``
times its rated current (framework 7.1); every motor; the grid at its
highest short-circuit power; the generators only off grid.

The peak current ``ip`` comes with it, by the equivalent frequency (method
c of the standard, ``short_circuit.kappa_method``).

A part of the network that is fed by converters alone has no voltage source
for the method to work with. That is the iteration of framework 7.2, which
needs the kernel stage K4. Until then such a part is judged by an upper
bound (``short_circuit.converter_only_island``): the sum of ``k`` times the
rated current of its converters, and the square root of two times that for
the peak.

:func:`ik_min` is the scan of the lowest currents, the short-circuit ratio
and the capacitive earth-fault current. Those are recorded, not judged.
"""

from __future__ import annotations

import csv
import itertools
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from .inputs import Mode
from .kernel import Kernel, stale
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
    ip_ka: dict[str, float] = field(default_factory=dict)  # their peak current
    converter_fed: list[str] = field(default_factory=list)  # judged buses fed by converters alone
    converter_bound_ka: dict[str, float] = field(default_factory=dict)  # for those: sum of k x rated current
    converter_mva: dict[str, float] = field(default_factory=dict)  # every judged bus: rated power of the converters of its island


@dataclass
class MinShortCircuit:
    """The lowest currents of one mode after one event, and what is recorded with them."""

    violations: list[str] = field(default_factory=list)
    ik_sources_ka: dict[str, float] = field(default_factory=dict)  # voltage sources alone (grid, generator), case "min"
    converter_ka: dict[str, float] = field(default_factory=dict)  # sum of k x rated current of the converters of the island
    converter_mva: dict[str, float] = field(default_factory=dict)  # rated power of the converters attached to the bus (no main transformer between)
    capacitive_a: dict[str, float | None] = field(default_factory=dict)  # level -> earth-fault current of the largest part; None: no data


def sources_in_service(network: NetworkModel, pcc: str, config: Mapping[str, Any]) -> dict[str, float]:
    """A dispatch that puts in service what the configuration wants for the highest currents."""
    return _dispatch(network, pcc, config["short_circuit"]["sources"])


def _dispatch(network: NetworkModel, pcc: str, rule: Mapping[str, Any]) -> dict[str, float]:
    wanted = {"converters": rule["converters"], "motors": rule["motors"], "generators": rule["generators_island" if pcc == "ISLAND" else "generators_grid_connected"]}
    for what, value in wanted.items():
        if value not in ("all_in_service", "out") and (what, value) != ("generators", ONE_PER_ISLAND):
            raise ValueError(f"short-circuit sources: {what} are 'all_in_service' or 'out', not {value!r}")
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
        for bus, value in found.ip_ka.items():
            out.ip_ka[bus] = max(value, out.ip_ka.get(bus, value))
        out.converter_fed = sorted(set(out.converter_fed) & set(found.converter_fed))
        out.converter_bound_ka = {b: v for b, v in out.converter_bound_ka.items() if b in out.converter_fed}
    return out


def ik_min(network: NetworkModel, state: State, event: Contingency, *, config: Mapping[str, Any], kernel: Kernel) -> MinShortCircuit:
    """The lowest currents of one mode after one event (``short_circuit.min``). Recorded, not judged.

    The voltage sources by ``case="min"`` of IEC 60909-0:2016: the lower
    voltage factor, the grid at its lowest short-circuit power, conductors
    at their end temperature, no motors. Off grid one generator per island
    runs, and of the choices the lowest current of each bus is kept. The
    converters are not in that calculation; the sum of ``k`` times their
    rated current is given beside it, to be added as magnitudes.
    """
    rule = config["short_circuit"]["min"]
    pcc = network.pcc_mode(state.switches)
    dispatch = _dispatch(network, pcc, rule["sources"])
    topology = analyse(network, state.switches, dispatch, event, config)
    if topology.violations:
        return MinShortCircuit(violations=list(topology.violations))
    dead = set(event.dead_buses)
    one = rule["sources"]["generators_island" if pcc == "ISLAND" else "generators_grid_connected"] == ONE_PER_ISLAND
    choices = [[g for g in island.generators if network.equipment[g].bus not in dead] for island in topology.islands] if one else []
    out = MinShortCircuit(capacitive_a=capacitive_current(network, topology, event, config))
    first, judged = True, []
    for chosen in itertools.product(*[c for c in choices if c]):
        found = _ik_max(network, state, event, {**dispatch, **{g: 1.0 for g in chosen}}, config, kernel, case=rule["case"])
        if found.violations:
            return MinShortCircuit(violations=list(found.violations))
        for bus, value in found.ik_ka.items():
            out.ik_sources_ka[bus] = value if first else min(value, out.ik_sources_ka.get(bus, value))
        judged = list(found.converter_mva)
        first = False
    # the converters attached to a bus: those it reaches without crossing a main transformer
    from .topology import components

    parts = components(network, topology.switches, frozenset(event.outages) | frozenset(network.main_transformers), topology.dead_buses)
    for bus in judged:
        out.converter_ka[bus] = _bound_ka(network, topology, bus, config)
        part = next(p for p in parts if bus in p)
        out.converter_mva[bus] = sum(eq.sn_mva for eq in network.of_kind("bess", "pv") if eq.bus in part and (eq.switch is None or topology.switches[eq.switch]))
    return out


def _bound_ka(network: NetworkModel, topology, bus: str, config: Mapping[str, Any]) -> float:
    """Sum of ``k`` times the rated current of the connected converters of the island of ``bus``, at its voltage."""
    island = topology.island_of(bus)
    factor = float(config["converter_short_circuit"]["contribution_factor"])
    total = sum(float(network.items[eq.id]["sc_reference"]["current_multiple_pu"]) * eq.sn_mva for eq in _converters(network, topology, island))
    return total / (math.sqrt(3.0) * network.vn_kv[bus]) * factor


def _converters(network: NetworkModel, topology, island) -> list:
    """The converters of an island whose breaker is closed."""
    return [eq for eq in network.of_kind("bess", "pv")
            if eq.bus in island.buses and (eq.switch is None or topology.switches[eq.switch])]


def capacitive_current(network: NetworkModel, topology, event: Contingency, config: Mapping[str, Any]) -> dict[str, float | None]:
    """The capacitive earth-fault current of the largest galvanically joined part of each judged level, in A.

    ``sqrt(3) * omega * C0 * Un`` over the lines in service of the part,
    from the zero-sequence capacitance of the network file; transformers
    separate the parts. ``None`` for a level whose lines give no such
    capacitance: no data, which is not zero. What the grid beyond the PCC
    adds is not in the network file and not in this number.
    """
    from .topology import branch_connected, components

    trafos = frozenset(b.id for b in network.branches.values() if b.kind == "transformer")
    parts = components(network, topology.switches, frozenset(event.outages) | trafos, topology.dead_buses)
    lines = {ln["id"]: ln for ln in network.data["lines"]}
    omega = 2.0 * math.pi * float(network.data["base"]["frequency_hz"])
    out: dict[str, float | None] = {}
    for level in config["short_circuit"]["ik_max_ka"]:
        vn = float(level)
        here = [ln for ln in lines.values() if network.vn_kv[ln["from_bus"]] == vn and float(ln.get("c0_nf_per_km") or 0.0) > 0.0]
        if not here:
            out[level] = None
            continue
        worst = 0.0
        for part in parts:
            if not topology.energized(next(iter(part))):
                continue
            farad = sum(
                float(ln["c0_nf_per_km"]) * 1e-9 * float(ln["length_km"]) * int(ln.get("parallel", 1))
                for ln in here if ln["from_bus"] in part and ln["to_bus"] in part
                and branch_connected(network, ln["id"], topology.switches, event.outages, topology.dead_buses)
            )
            worst = max(worst, math.sqrt(3.0) * omega * farad * vn * 1e3)
        out[level] = worst
    return out


def _ik_max(network: NetworkModel, state: State, event: Contingency, dispatch: Mapping[str, float], config: Mapping[str, Any], kernel: Kernel, *, case: str | None = None) -> ShortCircuit:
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
        connected = [eq for eq in network.of_kind("bess", "pv") if eq.bus in island.buses and scenario["sources"][eq.id]["mode"] != "off"]
        for bus in judged:
            out.converter_mva[bus] = sum(eq.sn_mva for eq in connected)
        if island.grids or generators:
            with_source |= island.buses
            continue
        # converters alone: no voltage source, the method does not apply (framework 7.2, K4)
        out.converter_fed += judged
        for bus in judged:
            total_mva = sum(float(network.items[eq.id]["sc_reference"]["current_multiple_pu"]) * eq.sn_mva for eq in connected)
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
    stale(net)  # whole columns were written
    if case is None:
        kernel.short_circuit(net, case=config["short_circuit"]["case"], ip=True, kappa_method=config["short_circuit"]["kappa_method"])
    else:
        kernel.short_circuit(net, case=case)
    ikss = net.res_bus_sc["ikss_ka"]
    for bus, index in net.tr4_metadata["ac_bus_indices"].items():
        if bus in with_source and network.vn_kv[bus] in levels and bus not in network.grid_buses and bus not in topology.intentionally_dead:
            value = float(ikss.at[index])
            if value == value:
                out.ik_ka[bus] = value
                if case is None:
                    out.ip_ka[bus] = float(net.res_bus_sc["ip_ka"].at[index])
    return out


def _judge(name: str, network: NetworkModel, found: ShortCircuit | None, values: Mapping[str, float], bound_scale: float, limits_of: Mapping[str, Any], config: Mapping[str, Any]) -> Verdict:
    if found is None:
        return Verdict(name, True, None, "no scan", evaluated=False)
    if found.violations:
        return Verdict(name, True, None, "combination not allowed", evaluated=False)
    limits = {float(k): float(v) for k, v in limits_of.items()}
    by_bound = config["short_circuit"]["converter_only_island"] == "sum_of_k_in_bound"
    margin, who = math.inf, ""
    for bus, value in values.items():
        limit = limits[network.vn_kv[bus]]
        m = (limit - value) / limit
        if m < margin:
            margin, who = m, f"{bus} {value:.2f} kA"
    if by_bound:
        for bus, bound in found.converter_bound_ka.items():
            limit = limits[network.vn_kv[bus]]
            m = (limit - bound_scale * bound) / limit
            if m < margin:
                margin, who = m, f"{bus} {bound_scale * bound:.2f} kA (converter-fed, upper bound)"
    note = f"; converter-fed, {'by upper bound' if by_bound else 'needs K4'}: {len(found.converter_fed)} buses" if found.converter_fed else ""
    if not who:
        return Verdict(name, True, None, "converter-fed only, needs K4" if found.converter_fed else "no judged bus is energized", evaluated=False)
    return Verdict(name, margin >= 0.0, margin, who + note)


def verdict(network: NetworkModel, found: ShortCircuit | None, config: Mapping[str, Any]) -> Verdict:
    """Ik max against the rated short-circuit current of the level (framework 5.1)."""
    return _judge("short_circuit", network, found, {} if found is None else found.ik_ka, 1.0, config["short_circuit"]["ik_max_ka"], config)


def peak_verdict(network: NetworkModel, found: ShortCircuit | None, config: Mapping[str, Any]) -> Verdict:
    """The peak current against the rated peak withstand current of the level (framework 5.1).

    A part fed by converters alone: the square root of two times its upper bound.
    """
    return _judge("peak_current", network, found, {} if found is None else found.ip_ka, math.sqrt(2.0), config["short_circuit"]["ip_max_ka"], config)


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
        record.update({f"ip_max_{level}kv_ka": max((v for b, v in item.ip_ka.items() if network.vn_kv[b] == float(level)), default=None) for level in by_level})
        record.update({"worst_bus": worst[0] or "", "converter_fed_buses": len(item.converter_fed),
                       "converter_bound_ka": max(item.converter_bound_ka.values(), default=None)})
        return cell_from_verdicts([interlock, verdict(network, item, config), peak_verdict(network, item, config)], config["binding_order"], record)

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
        out.writerow(["event", "mode", "pcc", "passed", "binding", "margin", "detail", "peak_current_margin", *keys])
        for event in matrix.rows:
            for mode in matrix.columns:
                cell = matrix.cell(event, mode)
                detail = next((v.detail for v in cell.verdicts if v.criterion == (cell.binding or "short_circuit")), "")
                peak = next((v for v in cell.verdicts if v.criterion == "peak_current"), None)
                out.writerow([event.id, mode.id, mode.pcc, int(cell.passed), cell.binding or "", "" if cell.margin is None else f"{cell.margin:.6f}", detail,
                              "" if peak is None or peak.margin is None else f"{peak.margin:.6f}",
                              *["" if cell.record[k] is None else (f"{cell.record[k]:.4f}" if isinstance(cell.record[k], float) else cell.record[k]) for k in keys]])


def scan_min(network: NetworkModel, modes: Sequence[Mode], events: Sequence[Contingency], *, config: Mapping[str, Any], kernel: Kernel) -> dict[tuple[str, str], MinShortCircuit]:
    """The lowest currents for every mode and event, by (mode ID, event ID)."""
    return {
        (mode.id, event.id): ik_min(network, network.initial_state(mode.switches, config=config), event, config=config, kernel=kernel)
        for mode in modes for event in events
    }


def _lowest(values: Mapping[str, float]) -> str | None:
    """The name with the lowest value; of values that differ by rounding only, the first by name."""
    return min(sorted(values), key=lambda name: round(values[name], 9), default=None)


def min_rows(network: NetworkModel, modes: Sequence[Mode], events: Sequence[Contingency], found: Mapping[tuple[str, str], MinShortCircuit], config: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One row per (event, mode) of the scan of the lowest currents.

    Per level the bus with the lowest current of the voltage sources, and
    the converter current to add to it. The short-circuit ratio is that
    lowest short-circuit power over the rated power of every converter
    attached to the bus (reached without crossing a main transformer), at
    the station buses of the configured level.
    """
    rule = config["short_circuit"]["min"]
    levels = list(config["short_circuit"]["ik_max_ka"])
    scr_level = float(rule["scr_level_kv"])
    rows = []
    for event in events:
        for mode in modes:
            item = found[(mode.id, event.id)]
            row: dict[str, Any] = {"event": event.id, "mode": mode.id, "pcc": mode.pcc, "allowed": int(not item.violations)}
            for level in levels:
                here = {b: v for b, v in item.ik_sources_ka.items() if network.vn_kv[b] == float(level)}
                bus = _lowest(here)
                row[f"ik_min_sources_{level}kv_ka"] = None if bus is None else here[bus]
                row[f"ik_min_{level}kv_bus"] = bus or ""
                row[f"converter_sum_{level}kv_ka"] = None if bus is None else item.converter_ka.get(bus)
            ratios = {
                b: math.sqrt(3.0) * network.vn_kv[b] * v / item.converter_mva[b]
                for b, v in item.ik_sources_ka.items()
                if network.vn_kv[b] == scr_level and b in network.station_buses and item.converter_mva.get(b)
            }
            bus = _lowest(ratios)
            row.update({"scr_min": None if bus is None else ratios[bus], "scr_bus": bus or "", "scr_converter_mva": None if bus is None else item.converter_mva[bus]})
            for level in levels:
                value = item.capacitive_a.get(level) if not item.violations else None
                row[f"capacitive_current_{level}kv_a"] = "no data" if (not item.violations and value is None) else value
            rows.append(row)
    return rows


def write_min(rows: Sequence[Mapping[str, Any]], path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    keys = list(rows[0]) if rows else []
    with open(path, "w", encoding="utf-8", newline="") as stream:
        out = csv.writer(stream, lineterminator="\n")
        out.writerow(keys)
        for row in rows:
            out.writerow(["" if row[k] is None else (f"{row[k]:.4f}" if isinstance(row[k], float) else row[k]) for k in keys])
