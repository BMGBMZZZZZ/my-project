"""Paths, inputs and file helpers shared by the handover, the self-check and the comparison."""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from ..inputs import (
    SECTIONS_FILE, TOPOLOGY_DIR, Mode, Section, read_availability, read_events, read_json, read_modes,
    read_network, read_sections,
)
from ..model import NetworkModel
from ..topology import Contingency

TOPOLOGY = "T4"
NOT_RUN_IN_PF = "未在 PowerFactory 中运行过"
RESULTS = Path("docs/study/results")
HANDOVER = RESULTS / "pf_handover" / TOPOLOGY
SECTIONS_DIR = Path("projects/tr4")  # inside the typical-operation-section checkout


@dataclass
class Inputs:
    """Everything the handover reads, loaded once."""

    cases: Path
    sections_root: Path
    results: Path
    config: dict[str, Any]
    data: dict[str, Any]  # network.json as read (with the configuration's overrides, none at the base)
    network: NetworkModel
    modes: dict[str, Mode]  # all 24
    events: list[Contingency]  # the formal 11
    event_rows: list[dict[str, str]]  # n1.csv as written
    availability: dict[str, list[str]]
    sections: list[Section]
    cover: list[dict[str, str]]  # cover.csv
    criteria_table: list[dict[str, str]]

    @property
    def cover_modes(self) -> list[str]:
        return [row["mode"] for row in self.cover]

    @property
    def topology_dir(self) -> Path:
        return self.cases / TOPOLOGY_DIR / TOPOLOGY


def load(cases: str | Path, sections_root: str | Path, results: str | Path, config: Mapping[str, Any]) -> Inputs:
    cases, sections_root, results = Path(cases), Path(sections_root), Path(results)
    base = cases / TOPOLOGY_DIR / TOPOLOGY
    data = read_network(base / "network.json", config)
    network = NetworkModel(data, config)
    modes = {m.id: m for m in read_modes(base / "modes.csv", network.pcc_switches)}
    return Inputs(
        cases=cases, sections_root=sections_root, results=results, config=dict(config), data=data, network=network,
        modes=modes, events=read_events(base / "n1.csv"), event_rows=read_rows(base / "n1.csv"),
        availability=read_availability(cases / TOPOLOGY_DIR / "grid_availability.json"),
        sections=read_sections(sections_root / SECTIONS_FILE),
        cover=read_rows(results / "e4" / TOPOLOGY / "cover.csv"),
        criteria_table=read_rows(results / "e4" / TOPOLOGY / "criteria_table.csv"),
    )


def read_rows(path: str | Path) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8-sig") as stream:
        return list(csv.DictReader(stream))


def fmt(value: Any) -> str:
    """One cell of a CSV: 9 significant digits for floats, ``NA`` for ``None`` and NaN, 1/0 for booleans."""
    if value is None:
        return "NA"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float):
        if value != value:
            return "NA"
        text = f"{value:.9g}"
        return "0" if text == "-0" else text
    return str(value)


def csv_text(columns: Sequence[str], rows: Iterable[Mapping[str, Any]]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        missing = set(columns) - set(row)
        if missing:
            raise KeyError(f"row lacks {sorted(missing)}")
        writer.writerow([fmt(row[c]) for c in columns])
    return out.getvalue()


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=1, sort_keys=False) + "\n"


def read_json_file(path: str | Path) -> Any:
    return read_json(path)


def pcc_of(mode: Mode) -> str:
    return mode.pcc
