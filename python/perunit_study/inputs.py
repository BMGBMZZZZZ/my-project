"""Readers of the study inputs (framework 3): sections, modes, events, grid availability."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from .topology import Contingency

TOPOLOGIES = ("T1", "T2", "T3", "T4")
TOPOLOGY_DIR = Path("projects/tr4/topology-study/topologies")
SECTIONS_FILE = Path("projects/tr4/out/tr4_element_P.csv")
START_SECTIONS_FILE = Path("projects/tr4/out/tr4_motor_start.csv")
WEIGHTS_FILE = Path("projects/tr4/out/tr4_sections.csv")
_START_META = ("base_section", "motor_started", "motor_P_after_MW", "balanced_by")
_SECTION_META = ("section_id", "kind", "group", "t_start_h", "dt_h", "state", "hour_used", "operation_state")


@dataclass(frozen=True)
class Section:
    id: str
    state: str  # as the section table writes it: "G" grid connected, "I" islanded
    kind: str
    dispatch_mw: Mapping[str, float]  # by element ID; generation positive, demand negative


@dataclass(frozen=True)
class Mode:
    id: str
    pcc: str
    switches: Mapping[str, bool]  # ties and PCC breakers
    legal_before_contingency: bool = True  # what the mode table says, with everything in service


@dataclass(frozen=True)
class Scenario:
    section: Section
    availability: str
    event: Contingency

    @property
    def id(self) -> str:
        return f"{self.section.id}|{self.availability}|{self.event.id}"


def read_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def read_network(path: str | Path, config: Mapping[str, Any]) -> Any:
    """A ``network.json``, with the values a sensitivity variant replaces (``input_overrides`` of the configuration).

    The file is not changed. Without the key this is :func:`read_json`.
    ``grid_short_circuit_power_mva`` sets the lowest and the highest
    short-circuit power of every external grid to one value;
    ``converter_current_multiple_pu`` sets the current multiple ``k`` of the
    converters of a kind (``bess``, ``pv``).
    """
    data = read_json(path)
    for key, value in (config.get("input_overrides") or {}).items():
        if key == "grid_short_circuit_power_mva":
            for grid in data.get("external_grids", []):
                grid["s_sc_min_mva"] = grid["s_sc_max_mva"] = float(value)
        elif key == "converter_current_multiple_pu":
            for converter in data["converters"]:
                if converter["kind"] in value:
                    converter["sc_reference"]["current_multiple_pu"] = float(value[converter["kind"]])
        else:
            raise ValueError(f"unknown input override {key!r}")
    return data


def _rows(path: str | Path) -> list[dict[str, str]]:
    with open(path, encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def read_sections(path: str | Path) -> list[Section]:
    sections = []
    for row in _rows(path):
        dispatch = {k: float(v) for k, v in row.items() if k not in _SECTION_META}
        sections.append(Section(row["section_id"], row["state"], row["kind"], dispatch))
    if len({s.id for s in sections}) != len(sections):
        raise ValueError(f"{path}: section IDs repeat")
    return sections


def read_start_sections(path: str | Path) -> list[tuple[Section, str]]:
    """The states before a motor start, each with the motor that starts (framework 4.4)."""
    out = []
    for row in _rows(path):
        dispatch = {k: float(v) for k, v in row.items() if k not in _SECTION_META and k not in _START_META}
        out.append((Section(row["section_id"], row["state"], row["kind"], dispatch), row["motor_started"]))
    return out


def read_weights(path: str | Path) -> dict[str, float]:
    """Hours of the year each section stands for (``weight_h``); 0 for an extreme section."""
    return {row["section_id"]: float(row["weight_h"]) for row in _rows(path)}


def read_modes(path: str | Path, pcc_switches: Mapping[str, str], *, legal_only: bool = False) -> list[Mode]:
    """The modes of a ``modes.csv``: every combination of ties and PCC state.

    A mode the table calls illegal is illegal with everything in service; an
    event can make it legal (one station line out, and both 35 kV ties may
    be closed). ``legal_only`` keeps the modes that are legal before any event.
    """
    modes = []
    for row in _rows(path):
        legal = row["legal"] == "1"
        if legal_only and not legal:
            continue
        switches = {k: v == "1" for k, v in row.items() if k.startswith("SW_")}
        switches.update({sid: name == row["pcc"] for name, sid in pcc_switches.items()})
        if row["pcc"] != "ISLAND" and row["pcc"] not in pcc_switches:
            raise ValueError(f"{path}: unknown PCC state {row['pcc']!r}")
        modes.append(Mode(row["mode_id"], row["pcc"], switches, legal))
    return modes


def read_events(path: str | Path) -> list[Contingency]:
    events = []
    for row in _rows(path):
        if row["kind"] == "none":
            events.append(Contingency(row["event_id"], row["category"]))
        elif row["kind"] in ("line", "transformer"):
            events.append(Contingency(row["event_id"], row["category"], outages=frozenset(row["elements"].split(";"))))
        elif row["kind"] == "bus":
            events.append(Contingency(row["event_id"], row["category"], dead_buses=frozenset({row["dead_bus"]})))
        else:
            raise ValueError(f"{path}: unknown event kind {row['kind']!r}")
    return events


def read_availability(path: str | Path) -> dict[str, list[str]]:
    """Grid availability state -> the PCC states a mode may take in it."""
    return {state: list(allowed) for state, allowed in read_json(path)["states"].items()}


def scenarios(sections: list[Section], availability: Mapping[str, Any], events: list[Contingency]) -> list[Scenario]:
    """Section x grid availability x event, every combination (framework 4.1)."""
    return [Scenario(s, a, e) for s in sections for a in availability for e in events]


def dispatch_matches(section: Section, availability: str, config: Mapping[str, Any]) -> bool:
    """Whether a section's dispatch was made for this grid availability.

    A grid-connected section goes with any state that has a grid, an
    islanded one with the states that have none. Any other pairing is
    "post-contingency, not re-dispatched" (framework 4.1).
    """
    rule = config["scenario"]
    islanded = availability in rule["island_availability"]
    if section.state in rule["island_states"]:
        return islanded
    if section.state in rule["grid_connected_states"]:
        return not islanded
    raise ValueError(f"section {section.id}: unknown state {section.state!r}")
