"""Engine reference results: chosen cells of the formal matrix solved again, with everything the network carries.

The formal results keep a verdict and a margin per cell (``matrix.csv``);
the bus voltages, branch flows, losses and tap positions behind them were
never written. This module solves a cell again with the judge of E3
(:func:`perunit_study.e2.make_judge`, criteria of E3, the short-circuit
scan of E3) and reads the solved network as the kernel left it after the
last solve of the cell. Nothing is solved differently from E3: the solve
functions are wrapped only to keep a copy of what they read.
"""

from __future__ import annotations

import math
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from .. import criteria, e2, e3, sc, solve
from ..inputs import Scenario, dispatch_matches
from ..kernel import Kernel, value
from ..matrix import Cell
from ..state import State
from .common import Inputs, TOPOLOGY, load

NAN = float("nan")


@dataclass(frozen=True)
class CellKey:
    section: str
    availability: str
    event: str
    mode: str

    @property
    def scenario(self) -> str:
        return f"{self.section}|{self.availability}|{self.event}"

    @property
    def id(self) -> str:
        return f"{self.scenario}@{self.mode}"

    @classmethod
    def parse(cls, text: str) -> "CellKey":
        scenario, mode = text.split("@")
        section, availability, event = scenario.split("|")
        return cls(section, availability, event, mode)


@dataclass
class Solved:
    key: CellKey
    cell: Cell
    tier: str
    matched: bool
    state_in: State
    state_out: State | None = None
    snapshot: dict[str, Any] = field(default_factory=dict)
    topology: Any = None
    result: Any = None


def _f(x: Any) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return NAN


def snapshot(net: Any, network: Any, topology: Any, scenario: Mapping[str, Any], result: Any) -> dict[str, Any]:
    """What the solved network carries, by model ID. Flows into a branch at its from (HV) end positive."""
    meta = net.tr4_metadata
    buses = {}
    for bus, index in meta["ac_bus_indices"].items():
        on = topology.energized(bus)
        buses[bus] = {
            "energized": on,
            "vm_pu": value(net, "res_bus", index, "vm_pu") if on else NAN,
            "va_degree": value(net, "res_bus", index, "va_degree") if on else NAN,
        }
    branches, sources, loads, shunts = {}, {}, {}, {}
    for asset, (table, index) in meta["equipment_indices"].items():
        if table in ("line", "trafo"):
            a, b = ("from", "to") if table == "line" else ("hv", "lv")
            loading = value(net, f"res_{table}", index, "loading_percent")
            carries = loading == loading
            get = (lambda col: value(net, f"res_{table}", index, col)) if carries else (lambda col: NAN)  # noqa: E731
            branches[asset] = {
                "type": table, "in_service": asset not in topology.out_of_service, "carries": carries,
                "p_from_mw": get(f"p_{a}_mw"), "q_from_mvar": get(f"q_{a}_mvar"),
                "p_to_mw": get(f"p_{b}_mw"), "q_to_mvar": get(f"q_{b}_mvar"),
                "i_from_ka": get(f"i_{a}_ka"), "i_to_ka": get(f"i_{b}_ka"),
                "loading_percent": loading if carries else NAN,
                "pl_mw": get("pl_mw"), "ql_mvar": get("ql_mvar"),
                "tap_pos": int(scenario["taps"].get(asset, 0)) if table == "trafo" else None,
            }
        elif table == "ext_grid":
            on = bool(net.ext_grid.at[index, "in_service"])
            sources[asset] = {"table": table, "role": "slack" if on else "off",
                              "p_mw": value(net, "res_ext_grid", index, "p_mw") if on else 0.0,
                              "q_mvar": value(net, "res_ext_grid", index, "q_mvar") if on else 0.0}
        elif table in ("gen", "sgen"):
            mode = scenario["sources"][asset]["mode"]
            on = mode != "off"
            sources[asset] = {"table": table, "role": mode,
                              "p_mw": value(net, f"res_{table}", index, "p_mw") if on else 0.0,
                              "q_mvar": value(net, f"res_{table}", index, "q_mvar") if on else 0.0}
        elif table in ("load", "motor"):
            on = bool(net[table].at[index, "in_service"])
            loads[asset] = {"table": table, "in_service": on,
                            "p_mw": value(net, f"res_{table}", index, "p_mw") if on else 0.0,
                            "q_mvar": value(net, f"res_{table}", index, "q_mvar") if on else 0.0}
        elif table == "shunt":
            on = bool(net.shunt.at[index, "in_service"])
            shunts[asset] = {"in_service": on, "q_inj_mvar": -value(net, "res_shunt", index, "q_mvar") if on else 0.0}
    regulators = {k: {"p_mw": p, "q_mvar": q} for k, (p, q) in result.regulator_pq.items()}
    return {"buses": buses, "branches": branches, "sources": sources, "loads": loads, "shunts": shunts,
            "regulators": regulators, "switches": dict(scenario["switches"]), "taps": dict(scenario["taps"]),
            "capacitors": dict(scenario["capacitors"])}


class _Capture:
    """Keeps the snapshot of the last network read into each result, and the last result a control loop returned."""

    def __init__(self) -> None:
        self.snaps: dict[int, tuple[Any, dict[str, Any]]] = {}
        self.last: tuple[Any, State] | None = None

    def __enter__(self) -> "_Capture":
        self._read, self._swc = solve._read, e2.solve_with_controls

        def read(net, network, topology, scenario, result):
            self._read(net, network, topology, scenario, result)
            self.snaps[id(result)] = (result, snapshot(net, network, topology, scenario, result))

        def swc(*args, **kwargs):
            result, state_out, log = self._swc(*args, **kwargs)
            self.last = (result, state_out)
            return result, state_out, log

        solve._read, e2.solve_with_controls = read, swc
        return self

    def __exit__(self, *exc) -> None:
        solve._read, e2.solve_with_controls = self._read, self._swc

    def take(self) -> tuple[Any, State, dict[str, Any]]:
        assert self.last is not None
        result, state_out = self.last
        found = self.snaps.get(id(result))
        snap = found[1] if found is not None and found[0] is result else {}
        self.snaps.clear()
        self.last = None
        return result, state_out, snap


def short_circuit(inp: Inputs, kernel: Kernel):
    """The Ik max scan of E3 for T4 (every mode x event), as the matrix used it."""
    return e3.short_circuit_scan(TOPOLOGY, inp.cases, inp.config, kernel)[1]


def solve_cells(inp: Inputs, keys: Sequence[CellKey], *, kernel: Kernel | None = None, found=None, keep: bool = True) -> list[Solved]:
    """Solve cells with the judge of E3; with ``keep`` also the solved network of each."""
    kernel = kernel or Kernel.from_cases(inp.cases)
    found = found if found is not None else short_circuit(inp, kernel)
    judge = e2.make_judge(inp.network, kernel, inp.config, criteria.E3_CRITERIA, found)
    sections = {s.id: s for s in inp.sections}
    events = {e.id: e for e in inp.events}
    out = []
    with _Capture() as capture:
        for key in keys:
            scenario = Scenario(sections[key.section], key.availability, events[key.event])
            mode = inp.modes[key.mode]
            matched = dispatch_matches(scenario.section, key.availability, inp.config)
            cell = judge(scenario, mode)
            result, state_out, snap = capture.take()
            solved = Solved(key, cell, e2.voltage_tier(scenario, matched, inp.config), matched,
                            inp.network.initial_state(mode.switches, config=inp.config))
            if keep:
                solved.state_out, solved.snapshot, solved.topology, solved.result = state_out, snap, result.topology, result
            out.append(solved)
    return out


def _chunk(args: tuple) -> list[tuple[str, str, dict[str, float | None], dict[str, bool]]]:
    cases, sections_root, results, config, keys = args
    inp = load(cases, sections_root, results, config)
    kernel = Kernel.from_cases(inp.cases)
    rows = []
    for s in solve_cells(inp, [CellKey.parse(k) for k in keys], kernel=kernel, keep=False):
        rows.append((s.key.id, e2.cell_text(s.cell),
                     {v.criterion: v.margin for v in s.cell.verdicts if v.evaluated},
                     {v.criterion: v.passed for v in s.cell.verdicts if v.evaluated}))
    return rows


def margins(inp: Inputs, keys: Sequence[CellKey], *, processes: int = 1, chunk: int = 60) -> dict[str, tuple[str, dict, dict]]:
    """Cell text and margin of every evaluated criterion, for many cells (solved in parallel, nothing kept)."""
    ids = [k.id for k in keys]
    jobs = [(str(inp.cases), str(inp.sections_root), str(inp.results), inp.config, ids[i:i + chunk]) for i in range(0, len(ids), chunk)]
    if processes > 1 and len(jobs) > 1:
        with ProcessPoolExecutor(max_workers=processes) as pool:
            parts = list(pool.map(_chunk, jobs))
    else:
        parts = list(map(_chunk, jobs))
    return {cid: (text, m, p) for part in parts for cid, text, m, p in part}


def adopted_cells(inp: Inputs) -> list[CellKey]:
    """The cells the criteria table puts in operation: every (availability, event) row x every section, its preferred mode."""
    keys = []
    for row in inp.criteria_table:
        if row["order"] != "首选":
            continue
        for s in inp.sections:
            keys.append(CellKey(s.id, row["availability"], row["event"], row["mode"]))
    return keys


def ik_min(inp: Inputs, kernel: Kernel, mode_ids: Iterable[str]) -> dict[tuple[str, str], Any]:
    modes = [inp.modes[m] for m in mode_ids]
    return sc.scan_min(inp.network, modes, inp.events, config=inp.config, kernel=kernel)


def finite(x: float | None) -> bool:
    return x is not None and not (isinstance(x, float) and math.isnan(x))
