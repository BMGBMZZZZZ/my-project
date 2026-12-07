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


def read_modes(path: str | Path, pcc_switches: Mapping[str, str]) -> list[Mode]:
    """The legal modes of a ``modes.csv``."""
    modes = []
    for row in _rows(path):
        if row["legal"] != "1":
            continue
        switches = {k: v == "1" for k, v in row.items() if k.startswith("SW_")}
        switches.update({sid: name == row["pcc"] for name, sid in pcc_switches.items()})
        if row["pcc"] != "ISLAND" and row["pcc"] not in pcc_switches:
            raise ValueError(f"{path}: unknown PCC state {row['pcc']!r}")
        modes.append(Mode(row["mode_id"], row["pcc"], switches))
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
