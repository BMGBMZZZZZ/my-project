"""A read-only view of a ``network.json`` (schema 1.1.0 of the TR4 cases)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .state import State


@dataclass(frozen=True)
class Branch:
    id: str
    kind: str  # "line" or "transformer"
    a: str  # from bus, or the high-voltage bus
    b: str  # to bus, or the low-voltage bus
    switches: tuple[tuple[str, str], ...]  # (switch id, bus it stands at)


@dataclass(frozen=True)
class Equipment:
    """Something with one terminal: a load, a motor, a capacitor, a source, an earthing transformer."""

    id: str
    kind: str  # load, motor, capacitor, generator, bess, pv, earthing_transformer
    bus: str
    switch: str | None
    sn_mva: float | None = None


class NetworkModel:
    def __init__(self, data: Mapping[str, Any], config: Mapping[str, Any]) -> None:
        self.data = data
        self.id = data.get("topology_variant", {}).get("id") or data.get("model_id", "")
        self.vn_kv = {b["id"]: float(b["vn_kv"]) for b in data["buses"] if b["kind"] == "ac"}
        self.switch_items = {s["id"]: s for s in data["switches"]}
        element_switches: dict[str, list[tuple[str, str]]] = {}
        for s in data["switches"]:
            if s["kind"] == "element":
                element_switches.setdefault(s["element_id"], []).append((s["id"], s["bus"]))

        self.branches: dict[str, Branch] = {}
        for ln in data["lines"]:
            self.branches[ln["id"]] = Branch(ln["id"], "line", ln["from_bus"], ln["to_bus"], tuple(element_switches.get(ln["id"], ())))
        for tr in data["transformers"]:
            self.branches[tr["id"]] = Branch(tr["id"], "transformer", tr["hv_bus"], tr["lv_bus"], tuple(element_switches.get(tr["id"], ())))
        self.couplers = {
            s["id"]: (s["bus"], s["other_bus"]) for s in data["switches"] if s["kind"] == "bus_bus"
        }

        def one(item_id: str) -> str | None:
            found = element_switches.get(item_id, ())
            if len(found) > 1:
                raise ValueError(f"{item_id} has more than one switch")
            return found[0][0] if found else None

        self.equipment: dict[str, Equipment] = {}
        for table, kind in (("loads", "load"), ("motors", "motor"), ("capacitors", "capacitor"), ("grounding_transformers", "earthing_transformer")):
            for item in data.get(table, []):
                self.equipment[item["id"]] = Equipment(item["id"], kind, item["bus"], one(item["id"]))
        for item in data.get("generators", []):
            self.equipment[item["id"]] = Equipment(item["id"], "generator", item["bus"], one(item["id"]), float(item["sn_mva"]))
        for item in data.get("converters", []):
            self.equipment[item["id"]] = Equipment(item["id"], item["kind"], item["ac_bus"], one(item["id"]), float(item["sn_mva"]))
        self.items = {
            item["id"]: item
            for table in ("loads", "motors", "capacitors", "generators", "converters", "grounding_transformers")
            for item in data.get(table, [])
        }
        self.grids = {g["id"]: g for g in data.get("external_grids", [])}
        self.grid_buses = {g["bus"] for g in self.grids.values()}

        prefixes = tuple(config["topology"]["station_bus_prefixes"])
        self.station_buses = {b for b in self.vn_kv if b.startswith(prefixes)}
        self.pcc_switches: dict[str, str] = dict(config["topology"]["pcc_switches"])
        self.removed_switches = set(data.get("topology_variant", {}).get("removed_switches", ()))
        self.ties: dict[str, str] = dict(config["topology"]["ties"])
        self.station_lines = [b for b in config["topology"]["station_lines"] if b in self.branches]
        self.main_transformers = [b for b in config["topology"]["main_transformers"] if b in self.branches]
        self.separation_transformers = [t for t in config["station_separation"]["transformers"] if t in self.branches]
        # the breakers the station-separation action opens: those the network file gives the transformer,
        # one at each side; a transformer without them gets two pseudo switches, "<id>:HV" and "<id>:LV"
        self.pseudo_switches: dict[str, tuple[str, str]] = {}
        self.separation_switches: dict[str, tuple[str, ...]] = {}
        for t in self.separation_transformers:
            branch = self.branches[t]
            own = {bus: sid for sid, bus in branch.switches}
            if branch.a in own and branch.b in own:
                self.separation_switches[t] = (own[branch.a], own[branch.b])
                continue
            self.pseudo_switches.update({f"{t}:HV": (t, branch.a), f"{t}:LV": (t, branch.b)})
            self.separation_switches[t] = (f"{t}:HV", f"{t}:LV")

    def section_bus(self, equipment_id: str) -> str | None:
        """The station bus a source hangs on: the nearest one along lines and transformers, whatever the switches."""
        start = self.equipment[equipment_id].bus
        seen, front = {start}, [start]
        while front:
            here = sorted(b for b in front if b in self.station_buses)
            if here:
                return here[0]
            reached = set()
            for branch in self.branches.values():
                for a, b in ((branch.a, branch.b), (branch.b, branch.a)):
                    if a in front and b not in seen:
                        reached.add(b)
            seen |= reached
            front = sorted(reached)
        return None

    def of_kind(self, *kinds: str) -> list[Equipment]:
        return sorted((e for e in self.equipment.values() if e.kind in kinds), key=lambda e: e.id)

    def initial_state(self, mode_switches: Mapping[str, bool] | None = None, *, config: Mapping[str, Any]) -> State:
        """The state a scan starts from: default switch positions, the mode's
        ties and PCC breakers on top, every tap at the configured position,
        every capacitor as configured."""
        switches = {sid: bool(s["default_closed"]) for sid, s in self.switch_items.items()}
        switches.update({sid: True for sid in self.pseudo_switches})
        for sid, closed in (mode_switches or {}).items():
            if sid not in switches:
                raise KeyError(f"{self.id} has no switch {sid}")
            switches[sid] = bool(closed)
        taps = {tr["id"]: int(config["solve"]["tap_position"]) for tr in self.data["transformers"]}
        capacitors = {c["id"]: bool(config["solve"]["capacitors_in_service"]) for c in self.data.get("capacitors", [])}
        return State(taps, capacitors, switches)

    def pcc_mode(self, switches: Mapping[str, bool]) -> str:
        """MINE, NEW, ... by the PCC breaker that is closed; ISLAND if none is."""
        closed = [name for name, sid in self.pcc_switches.items() if switches.get(sid)]
        if len(closed) > 1:
            raise ValueError(f"more than one PCC breaker is closed: {closed}")
        return closed[0] if closed else "ISLAND"
