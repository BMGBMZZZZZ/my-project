"""One case: network + input state -> result + output state (framework 9.3).

No loop that changes the state: load Q by the P/Q ratio of the network
file, capacitors and taps as the input state says. Off grid, one
grid-forming source per island is the balancing node. Without
``controls.enabled`` every converter runs at unity power factor and the
balancing one holds its terminal voltage (the baseline of E2). With it the
storage converters of an island regulate the voltage (framework 6.1), by
``controls.island_bess``:

``regulate_section_bus``
    The storage converters of a bus section hold the 35 kV bus of their
    section at the target and share the reactive power in proportion to
    their rating, each within its limits; the balancing converter has no
    limit. Sections joined by a closed tie are one group. A group whose
    converters are all at a limit no longer holds its bus. This takes a few
    power flows (:func:`_regulate`).
``pv_with_q_limits``
    Every storage converter holds its own terminal voltage within its limits.

Grid connected, a storage converter feeds in the reactive power the input
state names (``State.converter_q``, set by the control loops under
``controls.grid_bess``); every other converter runs at unity power factor.

The control loops that change the state are in :mod:`perunit_study.control`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from . import droop
from .kernel import Kernel, value
from .model import NetworkModel
from .state import State
from .topology import NO_EVENT, Contingency, Topology, analyse


@dataclass
class Result:
    topology: Topology
    solved: bool  # a power flow was run
    converged: bool
    bus_vm_pu: dict[str, float] = field(default_factory=dict)  # energized model buses
    line_loading_percent: dict[str, float] = field(default_factory=dict)
    trafo_loading_percent: dict[str, float] = field(default_factory=dict)
    source_pq: dict[str, tuple[float, float]] = field(default_factory=dict)  # sources in service: (MW, Mvar), generation positive
    grid_pq: dict[str, tuple[float, float]] = field(default_factory=dict)  # import positive
    loss_mw: float | None = None
    served: dict[str, bool] = field(default_factory=dict)  # loads and motors with a demand: supplied or not
    scenario: dict[str, Any] = field(default_factory=dict)  # what was handed to the kernel
    capacitors_available: list[str] = field(default_factory=list)  # connected to an energized bus
    power_flows: int = 0  # power flows this solve took
    regulation: list[dict[str, Any]] = field(default_factory=list)  # bus-voltage regulation by storage converters, one entry per group
    regulator_pq: dict[str, tuple[float, float]] = field(default_factory=dict)  # what is left at the stand-in sources: (MW, Mvar)
    droop: list[dict[str, Any]] = field(default_factory=list)  # with droop.enabled: one entry per island off grid (frequency deviation, shares)


@dataclass
class Group:
    """Storage converters that regulate one 35 kV bus together."""

    bus: str  # the regulated bus: the lowest ID of the buses the tie joins
    members: list[str]
    reference: str | None  # the balancing converter of the island, if it is a member: no reactive limit
    q_total: float = 0.0
    p_reference: float = 0.0
    held: bool = True
    at_limit: list[str] = field(default_factory=list)


def solve(
    network: NetworkModel,
    state: State,
    dispatch_mw: Mapping[str, float],
    contingency: Contingency = NO_EVENT,
    *,
    config: Mapping[str, Any],
    kernel: Kernel,
    motor_start: str | None = None,
) -> tuple[Result, State]:
    """Solve one case and return the result and the state it ends in.

    ``dispatch_mw`` gives active power by element ID, generation positive and
    demand negative (the sign convention of the section tables). The output
    state holds the switch positions after the automatic actions; taps and
    capacitors come back as they went in: this function controls nothing.
    ``motor_start`` names a motor that is replaced by its locked-rotor
    impedance (framework 6.5).
    """
    topology = analyse(network, state.switches, dispatch_mw, contingency, config)
    state_out = State(dict(state.taps), dict(state.capacitors), dict(topology.switches), dict(state.converter_q))
    if not config["droop"]["enabled"]:
        return _once(network, topology, state, dispatch_mw, config, kernel, motor_start, {}), state_out
    return _with_droop(network, topology, state, dispatch_mw, config, kernel, motor_start), state_out


def _once(network: NetworkModel, topology: Topology, state: State, dispatch_mw: Mapping[str, float], config: Mapping[str, Any], kernel: Kernel, motor_start: str | None, source_p: Mapping[str, float]) -> Result:
    """One solve with a balancing source per island; ``source_p`` replaces the active set-points of the sources it names."""
    result = Result(topology, solved=False, converged=False)
    groups = regulation_groups(network, topology, config)
    scenario = _scenario(network, topology, state, dispatch_mw, config, result, motor_start, groups, source_p)
    result.scenario = scenario
    if topology.violations or not any(i.energized for i in topology.islands):
        return result

    result.solved = True
    if groups:
        _regulate(network, topology, scenario, groups, result, config, kernel)
        return result
    net = kernel.realise(network.data, scenario, topology.out_of_service)
    result.power_flows = 1
    result.converged = kernel.run_power_flow(net, enforce_q_lims=bool(scenario["q_limits"]), **config["solve"]["power_flow"])
    if result.converged:
        _read(net, network, topology, scenario, result)
    return result


def droop_islands(network: NetworkModel, topology: Topology, scenario: Mapping[str, Any], dispatch_mw: Mapping[str, float], config: Mapping[str, Any]) -> list[tuple[str, list[droop.Unit]]]:
    """The islands off grid with the sources on droop in each: (balancing source of the power flow, units).

    On droop are the storage converters in service in the island and its
    generators that run (``droop.participants``); the set-point of each is
    its active power in the section.
    """
    found = []
    for island in topology.islands:
        if not island.reference or island.reference[0] == "grid":
            continue
        units = [
            droop.unit(eq.id, eq.kind, network.items[eq.id], float(dispatch_mw.get(eq.id, 0.0)), config)
            for eq in network.of_kind("bess", "generator")
            if eq.bus in island.buses and scenario["sources"][eq.id]["mode"] != "off"
        ]
        found.append((island.reference[1], units))
    return found


def _with_droop(network: NetworkModel, topology: Topology, state: State, dispatch_mw: Mapping[str, float], config: Mapping[str, Any], kernel: Kernel, motor_start: str | None) -> Result:
    """Solve with the sources of every island off grid sharing the active power by their droops (:mod:`perunit_study.droop`).

    The first solve is the one with a balancing source. An island with one
    source on droop is done with it. In the others the sum the sources feed
    in is split along the droops, the shares of all but the balancing
    source become set-points and the case is solved again, until every
    source carries its share within ``droop.tolerance_mw``.

    ``droop.curtailment``: where every source on droop of an island is at
    its lower limit and the island still has more active power than they
    can take, the photovoltaic plants of the island are turned down, each
    by the same part of its output, by what brings the sources back to
    their set-points. That is done once per island; the droops then share
    what the changed losses leave.
    """
    rule = config["droop"]
    tolerance, rounds = float(rule["tolerance_mw"]), int(rule["max_iterations"])
    result = _once(network, topology, state, dispatch_mw, config, kernel, motor_start, {})
    islands = droop_islands(network, topology, result.scenario, dispatch_mw, config)
    plants = _plants(network, topology, result.scenario, dispatch_mw) if rule["curtailment"]["enabled"] else {}
    shares: dict[str, droop.Shares] = {}
    curtailed: dict[str, dict[str, float]] = {}  # per island (its balancing source): MW taken off each plant
    reduced: dict[str, float] = {}  # the set-points of the plants that were turned down
    at_rest = True
    if result.converged:
        for done in range(rounds + 1):
            worst = 0.0
            again = False
            for reference, units in islands:
                if len(units) < 2:
                    continue
                total = sum(result.source_pq[u.id][0] for u in units)
                found = droop.share(total, units)
                shares[reference] = found
                surplus = sum(u.p0_mw for u in units) - total
                if not found.feasible and total < sum(u.p_min_mw for u in units) and reference not in curtailed and plants.get(reference):
                    output = sum(plants[reference].values())
                    part = min(1.0, surplus / output)
                    curtailed[reference] = {k: v * part for k, v in plants[reference].items()}
                    reduced.update({k: v * (1.0 - part) for k, v in plants[reference].items()})
                    shares[reference] = droop.Shares(0.0, {u.id: u.p0_mw for u in units}, (), True)  # where the sources are asked to go; shared again after the solve
                    again = True
                    continue
                worst = max([worst] + [abs(result.source_pq[u.id][0] - found.p_mw[u.id]) for u in units if found.feasible or u.id != reference])
            if worst <= tolerance and not again:
                break
            if done == rounds:
                at_rest = False
                break
            source_p = {u: p for reference, found in shares.items() for u, p in found.p_mw.items() if u != reference}
            flows = result.power_flows
            result = _once(network, topology, state, dispatch_mw, config, kernel, motor_start, {**source_p, **reduced})
            result.power_flows += flows
            if not result.converged:
                break
    isochronous = rule["single_source_frequency"] == "isochronous"
    for reference, units in islands:
        entry: dict[str, Any] = {"reference": reference, "units": [u.id for u in units], "p0_mw": {u.id: u.p0_mw for u in units}, "single": len(units) < 2, "curtailed_mw": curtailed.get(reference, {})}
        if result.converged:
            p = {u.id: result.source_pq[u.id][0] for u in units}
            if len(units) < 2:
                # one grid-forming source holds the frequency by itself, or follows its droop line
                x, limited, feasible = (None if not units else 0.0 if isochronous else droop.single(units[0], p[units[0].id])), [], True
            else:
                found = shares[reference]
                x, limited, feasible = found.x, list(found.at_limit), found.feasible
            entry.update({"p_mw": p, "df_hz": droop.deviation_hz(x, config), "at_limit": limited, "feasible": feasible, "at_rest": at_rest})
        result.droop.append(entry)
    if not at_rest:
        result.converged = False  # the shares did not come to rest: no state to judge
    return result


def _plants(network: NetworkModel, topology: Topology, scenario: Mapping[str, Any], dispatch_mw: Mapping[str, float]) -> dict[str, dict[str, float]]:
    """The photovoltaic plants that feed in, by the balancing source of their island off grid: their output in MW."""
    found: dict[str, dict[str, float]] = {}
    for island in topology.islands:
        if not island.reference or island.reference[0] == "grid":
            continue
        found[island.reference[1]] = {
            eq.id: float(dispatch_mw[eq.id]) for eq in network.of_kind("pv")
            if eq.bus in island.buses and scenario["sources"][eq.id]["mode"] != "off" and float(dispatch_mw.get(eq.id, 0.0)) > 0.0
        }
    return found


def regulation_groups(network: NetworkModel, topology: Topology, config: Mapping[str, Any]) -> list[Group]:
    """The groups of storage converters that regulate a bus, for ``controls.island_bess = regulate_section_bus``.

    Only in islands whose balancing source is a storage converter. A
    converter belongs to the station bus it hangs on, if that bus is in its
    island; buses joined by closed ties are one group. A converter without
    such a bus is not in a group and keeps the rule of the baseline.
    """
    if not config["controls"]["enabled"] or config["controls"]["island_bess"] != "regulate_section_bus":
        return []
    switches = topology.switches
    groups: list[Group] = []
    for island in topology.islands:
        if not island.reference or island.reference[0] != "bess":
            continue
        root = {b: b for b in island.buses}

        def find(x: str) -> str:
            while root[x] != x:
                root[x] = root[root[x]]
                x = root[x]
            return x

        for sid, (a, b) in network.couplers.items():
            if switches[sid] and a in root and b in root:
                root[find(a)] = find(b)
        by_node: dict[str, list[tuple[str, str]]] = {}
        for eq in network.of_kind("bess"):
            bus = network.section_bus(eq.id)
            if eq.bus in island.buses and bus in island.buses and (eq.switch is None or switches[eq.switch]):
                by_node.setdefault(find(bus), []).append((bus, eq.id))
        for found in by_node.values():
            members = sorted(m for _, m in found)
            groups.append(Group(min(b for b, _ in found), members, island.reference[1] if island.reference[1] in members else None))
    return sorted(groups, key=lambda g: g.bus)


def share(total: float, members: Sequence[str], sn: Mapping[str, float], limits: Mapping[str, tuple[float, float]], reference: str | None) -> tuple[dict[str, float], list[str], bool]:
    """Split the reactive power of a group in proportion to the ratings, each member within its limits.

    A member at its limit keeps it and the others share what is left, again
    in proportion; the balancing converter (``reference``) has no limit.
    Returns the split, the members at a limit, and whether the whole of
    ``total`` could be placed.
    """
    out: dict[str, float] = {}
    free = list(members)
    left = total
    while free:
        rated = sum(sn[m] for m in free)
        wanted = {m: left * sn[m] / rated for m in free}
        over = [m for m in free if m != reference and not limits[m][0] <= wanted[m] <= limits[m][1]]
        if not over:
            out.update(wanted)
            return out, sorted(m for m in out if m not in wanted), True
        for m in over:
            out[m] = min(max(wanted[m], limits[m][0]), limits[m][1])
            left -= out[m]
            free.remove(m)
    return out, sorted(out), abs(left) < 1e-12


def _regulate(network: NetworkModel, topology: Topology, scenario: dict[str, Any], groups: list[Group], result: Result, config: Mapping[str, Any], kernel: Kernel) -> None:
    """Solve with the storage converters regulating their buses: a fixed point of a few power flows.

    A stand-in voltage source at each regulated bus holds the target; in
    the group of the island's balancing converter it is the balancing node.
    What it feeds in is handed to the converters of the group, the active
    power to the balancing converter and the reactive power by
    :func:`share`, and the case is solved again, until the stand-in sources
    feed in nothing: then the converters alone hold the buses. A group that
    cannot place its reactive power loses its stand-in source and runs at
    its limits; if its bus then ends on the other side of the target, the
    limits were not needed and it is taken back in.
    """
    rule = config["controls"]["island_bess_regulation"]
    target, tolerance = float(rule["target_vm_pu"]), float(rule["tolerance_mva"])
    sn = {m: network.equipment[m].sn_mva for g in groups for m in g.members}
    limits = {m: (float(network.items[m]["q_min_mvar_source"]), float(network.items[m]["q_max_mvar_source"])) for m in sn}
    q: dict[str, float] = {m: 0.0 for m in sn}
    net = None
    for _ in range(int(rule["max_iterations"])):
        scenario["sources"] = {k: dict(v) for k, v in scenario["sources"].items()}  # a new object: the kernel keeps the last one to tell a change
        for g in groups:
            for m in g.members:
                scenario["sources"][m]["q_mvar"] = q[m]
            if g.reference is not None:
                scenario["sources"][g.reference]["p_mw"] = g.p_reference
        scenario["bus_regulators"] = {g.bus: {"slack": g.reference is not None, "vm_pu": target} for g in groups if g.held}
        if net is None:
            net = kernel.realise(network.data, scenario, topology.out_of_service)
        else:
            kernel.set_converters(net, scenario, sn)  # nothing else changes between these power flows
        result.power_flows += 1
        if not kernel.run_power_flow(net, enforce_q_lims=False, **config["solve"]["power_flow"]):
            result.converged = False
            return
        left = {bus: (value(net, "res_gen", index, "p_mw"), value(net, "res_gen", index, "q_mvar")) for bus, index in net.tr4_metadata["regulator_indices"].items() if bus in scenario["bus_regulators"]}
        moved = False
        for g in groups:
            if not g.held:
                # at a limit and the bus beyond the target on the side the limit pushes to: the limit was not needed
                vm = value(net, "res_bus", net.tr4_metadata["ac_bus_indices"][g.bus], "vm_pu")
                total = sum(q[m] for m in g.members)
                if (total > 0.0 and vm > target) or (total < 0.0 and vm < target):
                    g.held, g.q_total, moved = True, total, True
                continue
            p_left, q_left = left[g.bus]
            if max(abs(p_left), abs(q_left)) <= tolerance:
                continue
            moved = True
            g.p_reference += p_left
            g.q_total += q_left
            split, g.at_limit, placed = share(g.q_total, g.members, sn, limits, g.reference)
            q.update(split)
            if not placed:
                g.held = False
        if not moved:
            result.converged = True
            _read(net, network, topology, scenario, result)
            result.regulator_pq = left
            result.regulation = [{"bus": g.bus, "members": list(g.members), "held": g.held, "at_limit": list(g.at_limit)} for g in groups]
            return
    result.converged = False  # the regulation did not come to rest: no state to judge


def _scenario(network: NetworkModel, topology: Topology, state: State, dispatch_mw: Mapping[str, float], config: Mapping[str, Any], result: Result, motor_start: str | None = None, groups: Sequence[Group] = (), source_p: Mapping[str, float] | None = None) -> dict[str, Any]:
    """The kernel's scenario for a topology: who is connected, and with what."""
    switches = topology.switches
    served = result.served
    hold_voltage = config["controls"]["enabled"] and config["controls"]["island_bess"] == "pv_with_q_limits"
    q_limits: dict[str, tuple[float, float]] = {}

    def live(item_id: str) -> bool:
        eq = network.equipment[item_id]
        return topology.energized(eq.bus) and (eq.switch is None or switches[eq.switch])

    references = {i.reference[1] for i in topology.islands if i.reference and i.reference[0] != "grid"}
    regulating = {m: g for g in groups for m in g.members}
    sources: dict[str, dict[str, Any]] = {}
    source_p = source_p or {}  # active set-points that replace those of the dispatch (droop shares)
    for eq in network.of_kind("generator", "bess", "pv"):
        p = float(source_p.get(eq.id, dispatch_mw.get(eq.id, 0.0)))
        vm = float(network.items[eq.id]["vm_pu_source"])
        if not live(eq.id):
            sources[eq.id] = {"mode": "off"}
        elif eq.id in regulating:
            # regulates the bus of its section with its group; the balancing one takes what is left of the active power
            sources[eq.id] = {"mode": "pq", "p_mw": 0.0 if eq.id == regulating[eq.id].reference else p, "q_mvar": 0.0}
        elif eq.id in references:
            sources[eq.id] = {"mode": "slack", "vm_pu": vm}
        elif eq.kind == "bess" and hold_voltage and (topology.island_of(eq.bus).reference or ("grid",))[0] != "grid":
            # a grid-forming converter beside the balancing one: it holds its voltage within its limits
            sources[eq.id] = {"mode": "pv", "p_mw": p, "vm_pu": vm}
            q_limits[eq.id] = (float(network.items[eq.id]["q_min_mvar_source"]), float(network.items[eq.id]["q_max_mvar_source"]))
        elif eq.kind == "bess" and state.converter_q.get(eq.id) and topology.island_of(eq.bus).reference[0] == "grid":
            # grid connected, asked for reactive power by the controller (controls.grid_bess); it may carry no active power
            sources[eq.id] = {"mode": "pq", "p_mw": p, "q_mvar": float(state.converter_q[eq.id])}
        elif p == 0.0 and eq.id not in source_p:
            sources[eq.id] = {"mode": "off"}
        elif eq.kind == "generator":
            sources[eq.id] = {"mode": "pv", "p_mw": p, "vm_pu": vm}  # config: non_slack_generator
        else:
            sources[eq.id] = {"mode": "pq", "p_mw": p, "q_mvar": 0.0}  # config: converter_cos_phi = 1

    loads: dict[str, dict[str, Any]] = {}
    for eq in network.of_kind("load"):
        item = network.items[eq.id]
        p = -float(dispatch_mw.get(eq.id, 0.0))
        if p < 0:
            raise ValueError(f"{eq.id}: a load cannot generate ({-p} MW)")
        on = live(eq.id)
        if p > 0:
            served[eq.id] = on
        loads[eq.id] = {"in_service": on, "p_mw": p, "q_mvar": p * item["q_mvar"] / item["p_mw"]}
    motors: dict[str, dict[str, Any]] = {}
    for eq in network.of_kind("motor"):
        item = network.items[eq.id]
        p = -float(dispatch_mw.get(eq.id, 0.0))
        if p < 0:
            raise ValueError(f"{eq.id}: a motor cannot generate ({-p} MW)")
        rated = item["pn_mech_mw"] / (item["efficiency_percent"] / 100.0)
        on = live(eq.id) and p > 0
        if p > 0:
            served[eq.id] = on
        motors[eq.id] = {"in_service": on, "loading_percent": 100.0 * p / rated}
    result.capacitors_available = [eq.id for eq in network.of_kind("capacitor") if live(eq.id)]
    capacitors = {eq.id: bool(state.capacitors.get(eq.id, False)) and live(eq.id) for eq in network.of_kind("capacitor")}
    motor_starts: dict[str, tuple[float, float]] = {}
    if motor_start is not None:
        item = network.items[motor_start]
        if motors[motor_start]["in_service"]:
            raise ValueError(f"{motor_start} is running in this dispatch; it cannot start")
        if live(motor_start):
            rule = config["motor_start"]
            s_start = float(item[rule["current_multiple"]]) * item["pn_mech_mw"] / (item["efficiency_percent"] / 100.0 * item["cos_phi"])
            pf = float(rule["power_factor"])
            motor_starts[motor_start] = (s_start * pf, s_start * (1.0 - pf * pf) ** 0.5)  # at rated voltage; constant impedance
    real = {sid: closed for sid, closed in switches.items() if sid in network.switch_items}
    changer = config["tap_control"]
    return {
        "switches": real, "sources": sources, "loads": loads, "motors": motors, "capacitors": capacitors,
        "taps": dict(state.taps),
        "tap_changer": {k: changer[k] for k in ("transformers", "side", "steps_each_side", "step_percent")},
        "q_limits": q_limits,
        "motor_starts": motor_starts,
    }


def _read(net: Any, network: NetworkModel, topology: Topology, scenario: Mapping[str, Any], result: Result) -> None:
    meta = net.tr4_metadata
    for bus, index in meta["ac_bus_indices"].items():
        if topology.energized(bus):
            result.bus_vm_pu[bus] = value(net, "res_bus", index, "vm_pu")
    loss = 0.0
    for asset, (table, index) in meta["equipment_indices"].items():
        if table in ("line", "trafo"):
            loading = value(net, f"res_{table}", index, "loading_percent")
            if loading == loading:  # not NaN: the branch carries current
                target = result.line_loading_percent if table == "line" else result.trafo_loading_percent
                target[asset] = loading
                loss += value(net, f"res_{table}", index, "pl_mw")
        elif table == "ext_grid":
            if bool(net.ext_grid.at[index, "in_service"]):
                result.grid_pq[asset] = (value(net, "res_ext_grid", index, "p_mw"), value(net, "res_ext_grid", index, "q_mvar"))
        elif table in ("gen", "sgen") and scenario["sources"][asset]["mode"] != "off":
            result.source_pq[asset] = (value(net, f"res_{table}", index, "p_mw"), value(net, f"res_{table}", index, "q_mvar"))
    result.loss_mw = loss
