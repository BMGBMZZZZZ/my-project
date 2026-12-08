"""Connectivity after a contingency, and the automatic actions that follow.

The judged instant is "automatic actions done, no manual re-dispatch"
(framework 4.2). The actions are: breakers at a faulted bus trip; source
breakers follow the dispatch; a load station that is cut off from the
new-energy station without an external grid opens both sides of its main
transformers and runs its 10 kV on the generators (framework 7.4, item 5);
the earthing-transformer breakers follow the interlock "open when grid
connected, one per island when islanded" (framework 7.4, item 1).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from .model import NetworkModel


@dataclass(frozen=True)
class Contingency:
    """Elements out of service and buses that are faulted and cleared."""

    id: str = "NONE"
    category: str = "正常"
    outages: frozenset[str] = frozenset()
    dead_buses: frozenset[str] = frozenset()


NO_EVENT = Contingency()


@dataclass
class Island:
    buses: frozenset[str]
    grids: list[str]
    bess: list[str]
    generators: list[str]
    reference: tuple[str, str] | None = None  # (kind, id) of the balancing source
    earthing_in_service: list[str] = field(default_factory=list)

    @property
    def energized(self) -> bool:
        return self.reference is not None


@dataclass
class Topology:
    pcc: str
    switches: dict[str, bool]
    out_of_service: set[str]  # branches that carry nothing: outages, dead ends, opened transformers
    dead_buses: frozenset[str]
    islands: list[Island]
    violations: list[str]
    separated: list[str]  # transformers opened on both sides by the station-separation action
    intentionally_dead: set[str]  # buses left without voltage by that action
    started: list[str]  # generators started as the reference of an island
    after_contingency: bool = False  # an element is out or a bus was faulted and cleared

    def island_of(self, bus: str) -> Island | None:
        return next((i for i in self.islands if bus in i.buses), None)

    def energized(self, bus: str) -> bool:
        island = self.island_of(bus)
        return island is not None and island.energized


def components(model: NetworkModel, switches: Mapping[str, bool], outages=frozenset(), dead_buses=frozenset()) -> list[frozenset[str]]:
    """Sets of AC buses joined by branches in service and closed switches."""
    parent = {b: b for b in model.vn_kv if b not in dead_buses}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def join(a: str, b: str) -> None:
        if a in parent and b in parent:
            parent[find(a)] = find(b)

    for branch in model.branches.values():
        if branch_connected(model, branch.id, switches, outages, dead_buses):
            join(branch.a, branch.b)
    for sid, (a, b) in model.couplers.items():
        if switches[sid]:
            join(a, b)
    groups: dict[str, set[str]] = {}
    for bus in parent:
        groups.setdefault(find(bus), set()).add(bus)
    return sorted((frozenset(g) for g in groups.values()), key=lambda g: sorted(g))


def branch_connected(model: NetworkModel, branch_id: str, switches: Mapping[str, bool], outages, dead_buses) -> bool:
    branch = model.branches[branch_id]
    if branch_id in outages or branch.a in dead_buses or branch.b in dead_buses:
        return False
    if not all(switches[sid] for sid, _ in branch.switches):
        return False
    return all(switches[sid] for sid, (tr, _) in model.pseudo_switches.items() if tr == branch_id)


def ring_violations(model: NetworkModel, switches: Mapping[str, bool], outages, dead_buses, rules: Mapping[str, Any]) -> list[str]:
    """The ring and transfer rules, on the network as it is after the event.

    A station ring: both 35 kV ties closed while both station lines carry.
    An electromagnetic ring across the voltage levels: both station lines and
    both main transformers carry, the new-energy side is joined, the 10 kV
    tie is closed and the 35 kV side of the load station is not joined. A
    line or transformer that the event has taken out no longer closes a
    ring, so a tie position that is forbidden before the event can be
    allowed after it.

    Power transfer between two 35 kV parts through the 10 kV tie
    (:func:`transfer_via_10kv`) is forbidden in the configured scope:
    ``never``, ``post_contingency`` (only when the event took something
    out; without an event the mode tables decide) or ``always``.
    """

    def carries(branches) -> bool:
        return len(branches) == 2 and all(branch_connected(model, b, switches, outages, dead_buses) for b in branches)

    def joined(name: str) -> bool:  # the buses are merged, or the tie is closed
        tie = model.ties[name]
        return tie in model.removed_switches or bool(switches.get(tie))

    def closed(name: str) -> bool:  # a tie that exists and is closed
        tie = model.ties[name]
        return tie not in model.removed_switches and bool(switches.get(tie))

    lines, trafos = carries(model.station_lines), carries(model.main_transformers)
    found = []
    if rules["forbid_station_ring_via_both_ties"] and lines and closed("new_35") and closed("load_35"):
        found.append("STATION_RING_VIA_BOTH_TIES")
    if rules["forbid_em_ring_35_10"] and lines and trafos and joined("new_35") and not joined("load_35") and joined("load_10"):
        found.append("EM_RING_35_10")
    scope = rules["forbid_35kv_transfer_via_10kv_tie"]
    if scope not in ("never", "post_contingency", "always"):
        raise ValueError(f"unknown scope {scope!r} of forbid_35kv_transfer_via_10kv_tie")
    after_event = bool(outages or dead_buses)
    if (scope == "always" or (scope == "post_contingency" and after_event)) and transfer_via_10kv(model, switches, outages, dead_buses):
        found.append("TRANSFER_35_VIA_10_TIE")
    return found


def transfer_via_10kv(model: NetworkModel, switches: Mapping[str, bool], outages, dead_buses) -> bool:
    """Two 35 kV parts that exchange power only through the 10 kV side.

    Both main transformers carry and their 10 kV sides are joined, while
    without the two transformers their 35 kV sides are not connected, and
    each of those 35 kV parts holds a grid or a source. A 35 kV section
    that is only energized backwards through its transformer, with nothing
    else on it, transfers nothing and is allowed.
    """
    trafos = model.main_transformers
    if len(trafos) != 2 or not all(branch_connected(model, t, switches, outages, dead_buses) for t in trafos):
        return False
    parts = components(model, switches, frozenset(outages) | frozenset(trafos), dead_buses)

    def part(bus: str) -> frozenset[str]:
        return next(p for p in parts if bus in p)

    first, second = (model.branches[t] for t in trafos)
    if part(first.a) == part(second.a) or part(first.b) != part(second.b):
        return False

    def feeds(buses: frozenset[str]) -> bool:
        island = _classify(model, buses, switches)
        return bool(island.grids or island.bess or any(e.bus in buses for e in model.of_kind("pv")))

    return feeds(part(first.a)) and feeds(part(second.a))


def _classify(model: NetworkModel, buses: frozenset[str], switches: Mapping[str, bool]) -> Island:
    grids = sorted(g["id"] for g in model.grids.values() if g["bus"] in buses and g["pcc_bus"] in buses and switches[g["switch_id"]])
    bess = [e.id for e in model.of_kind("bess") if e.bus in buses]
    generators = [e.id for e in model.of_kind("generator") if e.bus in buses]
    return Island(buses, grids, bess, generators)


def analyse(model: NetworkModel, switches_in: Mapping[str, bool], dispatch_mw: Mapping[str, float], event: Contingency, config: Mapping[str, Any]) -> Topology:
    """Apply a contingency and the automatic actions to a switch state."""
    switches = dict(switches_in)
    pcc = model.pcc_mode(switches)
    dead = frozenset(event.dead_buses)
    unknown = (set(event.outages) - set(model.branches)) | (set(dead) - set(model.vn_kv))
    if unknown:
        raise KeyError(f"{model.id} has no element {sorted(unknown)}")

    # Every breaker at a faulted bus trips.
    for sid, item in model.switch_items.items():
        if item["bus"] in dead or item.get("other_bus") in dead:
            switches[sid] = False
    for sid, (_, bus) in model.pseudo_switches.items():
        if bus in dead:
            switches[sid] = False
    # A generator breaker follows the dispatch.
    for gen in model.of_kind("generator"):
        if gen.switch is not None:
            switches[gen.switch] = gen.bus not in dead and dispatch_mw.get(gen.id, 0.0) != 0.0

    def station_islands() -> list[Island]:
        found = [_classify(model, buses, switches) for buses in components(model, switches, event.outages, dead)]
        return [i for i in found if i.buses & model.station_buses]

    islands = station_islands()
    rules = config["interlocks"]
    violations: list[str] = []
    if pcc != "ISLAND":
        if rules["split_islands"]["grid_connected"] == "forbid" and (len(islands) > 1 or not all(i.grids for i in islands)):
            violations.append("SPLIT_WHEN_GRID_CONNECTED")
    else:
        if rules["split_islands"]["island"] == "forbid" and len(islands) > 1:
            violations.append("SPLIT_ISLANDS")
        if rules["forbid_dead_island"] and any(not (i.bess or i.generators) for i in islands):
            violations.append("DEAD_ISLAND")

    violations += ring_violations(model, switches, event.outages, dead, rules)

    # A part with generators only: open both sides of its main transformers,
    # its 35 kV goes out of operation, the generators carry the 10 kV.
    separated: list[str] = []
    intentionally_dead: set[str] = set()
    if config["station_separation"]["enabled"] and not violations:
        level = float(config["grounding"]["voltage_level_kv"])
        for island in islands:
            if island.grids or island.bess or not island.generators:
                continue
            for tr in model.separation_transformers:
                branch = model.branches[tr]
                if {branch.a, branch.b} & island.buses and branch_connected(model, tr, switches, event.outages, dead):
                    for sid in model.separation_switches[tr]:
                        switches[sid] = False
                    separated.append(tr)
            intentionally_dead |= {b for b in island.buses if model.vn_kv[b] == level}
        if separated:
            islands = station_islands()

    # One reference per island: the grid, else a storage converter, else a generator.
    started: list[str] = []
    for island in islands:
        for kind in config["solve"]["slack"]["priority"]:
            candidates = {"grid": island.grids, "bess": island.bess, "generator": island.generators}[kind]
            if kind == "generator":  # one that runs already before one that would have to be started
                candidates = sorted(candidates, key=lambda g: (dispatch_mw.get(g, 0.0) == 0.0, g))
            if candidates:
                island.reference = (kind, candidates[0])  # lowest ID: the lists are sorted
                break
        if island.reference and island.reference[0] == "generator":
            gen = model.equipment[island.reference[1]]
            if gen.switch is not None and not switches[gen.switch]:
                switches[gen.switch] = True
                started.append(gen.id)
    intentionally_dead = {b for b in intentionally_dead if not any(b in i.buses and i.energized for i in islands)}

    # Two generators are not run in parallel, whether on one 10 kV section or through the 35 kV
    # (confirmed 2026-12-08). Judged on the islands as they are after the station has separated.
    if rules["forbid_parallel_generators"]:
        running = lambda g: switches[model.equipment[g].switch] if model.equipment[g].switch is not None else dispatch_mw.get(g, 0.0) != 0.0  # noqa: E731
        if any(sum(running(g) for g in i.generators) > 1 for i in islands):
            violations.append("GENERATORS_IN_PARALLEL")

    # Earthing transformers: open when grid connected, one per island when islanded.
    level = float(config["grounding"]["voltage_level_kv"])
    earthing = model.of_kind("earthing_transformer")
    rule = config["grounding"]["interlock"]["grid_connected" if pcc != "ISLAND" else "island"]
    if rule == "all_open":
        for z in earthing:
            switches[z.switch] = False
    elif rule == "one_per_island":
        for z in earthing:
            switches[z.switch] = False
        for island in islands:
            if island.energized and any(model.vn_kv[b] == level for b in island.buses):
                here = [z for z in earthing if z.bus in island.buses]
                if here:
                    switches[here[0].switch] = True
    elif rule != "as_given":
        raise ValueError(f"unknown earthing interlock {rule!r}")
    for z in earthing:
        if z.bus in dead:
            switches[z.switch] = False
    for island in islands:
        island.earthing_in_service = [z.id for z in earthing if z.bus in island.buses and switches[z.switch]]

    out = {b for b in model.branches if not branch_connected(model, b, switches, event.outages, dead)}
    # A branch whose only open point is its own breaker still hangs on the far bus; one that is
    # opened at a bus without a breaker of its own (outage, dead end, both sides) carries nothing.
    out = {
        b for b in out
        if b in event.outages or model.branches[b].a in dead or model.branches[b].b in dead or b in separated
        or any(not switches[sid] for sid, (tr, _) in model.pseudo_switches.items() if tr == b)
    }
    return Topology(pcc, switches, out, dead, islands, sorted(violations), sorted(set(separated)), intentionally_dead, started, bool(event.outages or event.dead_buses))
