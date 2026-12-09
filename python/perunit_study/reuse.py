"""R: what the stored results of E3 to E5 say again, read another way.

Nothing here solves a power flow or a short circuit, and no criterion,
limit or ranking rule is touched. The five parts read the files E3, E4 and
E5 wrote (``cells.csv``, ``ik_max.csv``, ``ik_min.csv``, ``cover.csv``,
``criteria_table.csv``, the matrices of the E5 variants):

R1  envelope per object (a switch and what it connects), of the passing cells;
R2  what binds the failing cells, and what each single change of E5 wins back;
R3  pre-screen of overcurrent protection: lowest fault current over highest load current;
R4  the modes of the best topology's cover as a graph, with a switching sequence per pair;
R5  energy lost in a year, by topology, as a quantity beside the ranking.

What the stored results resolve (confirmed 2026-12-09): a cell keeps the
worst value of the network, not a value per element or per bus, and a
short-circuit scan keeps the worst bus of each voltage level. R1 and R3
therefore give every object the extremes of its voltage level, which bound
its own values from the safe side, and a load current only where the
element is a line or a transformer (the largest loading of its kind times
its own rated current). The values an object has of its own are the ones
of the cells that name it as the worst element.
"""

from __future__ import annotations

import csv
import json
import math
from collections import Counter, deque
from pathlib import Path
from typing import Any, Callable, Hashable, Iterable, Mapping, Sequence

from . import config as config_module
from . import provenance
from .inputs import TOPOLOGIES, TOPOLOGY_DIR, WEIGHTS_FILE, read_events, read_modes, read_network
from .model import NetworkModel
from .topology import NO_EVENT, analyse

SCOPES = ("all_passing", "cover_modes")
ISLAND = "ISLAND"
NOT_VIABLE = "过流保护不成立"
NO_DATA = "无数据"
NO_LOAD_CURRENT = "无负荷电流数据"
VIABLE = "成立"
NO_PATH = "无合法路径"


def _rows(path: str | Path) -> list[dict[str, str]]:
    with open(path, encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def _number(text: str | None) -> float | None:
    try:
        return float(text) if text not in (None, "") else None
    except ValueError:  # "no data"
        return None


def _write(path: Path, rows: Sequence[Mapping[str, Any]], columns: Sequence[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    names = list(columns) if columns is not None else list(dict.fromkeys(k for r in rows for k in r))
    with open(path, "w", encoding="utf-8", newline="") as stream:
        out = csv.DictWriter(stream, names, lineterminator="\n", extrasaction="ignore")
        out.writeheader()
        for row in rows:
            out.writerow({k: _text(row.get(k)) for k in names})


def _text(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, float):
        return f"{value:.6f}"
    return value


def level_key(vn_kv: float) -> str:
    return config_module.level_key(vn_kv)


def cell_id(row: Mapping[str, str]) -> str:
    return f"{row['scenario']}@{row['mode']}"


# --------------------------------------------------------------------------- objects


def objects(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One object per switch of a network file: the switch and the element it connects.

    The data has no table of bays, so none is made up here. ``rated_ka`` is
    the rated current of a line (``max_i_ka`` times the parallel systems) or
    of a transformer at the side of the switch; nothing else has one in the
    data. ``loading_of`` says whose loading the cells keep for it.
    """
    vn = {b["id"]: float(b["vn_kv"]) for b in data["buses"] if b["kind"] == "ac"}
    kinds: dict[str, tuple[str, Mapping[str, Any]]] = {}
    for table, kind in (("lines", "line"), ("transformers", "transformer"), ("loads", "load"), ("motors", "motor"), ("capacitors", "capacitor"),
                        ("generators", "generator"), ("converters", "converter"), ("grounding_transformers", "earthing_transformer")):
        for item in data.get(table, []):
            kinds[item["id"]] = (kind, item)
    found = []
    for switch in data["switches"]:
        bus = switch["bus"]
        row: dict[str, Any] = {"object": switch["id"], "switch": switch["id"], "element": "", "kind": "coupler", "bus": bus, "level_kv": vn[bus], "rated_ka": None, "loading_of": ""}
        if switch["kind"] == "element":
            kind, item = kinds[switch["element_id"]]
            row.update({"element": switch["element_id"], "kind": kind})
            if kind == "line":
                row.update({"rated_ka": float(item["max_i_ka"]) * float(item.get("parallel") or 1), "loading_of": "line"})
            elif kind == "transformer":
                side = float(item["vn_hv_kv"] if bus == item["hv_bus"] else item["vn_lv_kv"])
                row.update({"rated_ka": float(item["sn_mva"]) / (math.sqrt(3.0) * side), "loading_of": "trafo"})
        found.append(row)
    return found


# --------------------------------------------------------------------------- R1


def _named(detail: str) -> tuple[str, float | None]:
    """``"LINE_STATION_I 28.1%"`` or ``"TR_MAIN_II 101.7% of 130%"`` -> the element and its loading in percent."""
    words = detail.split(" ")
    return words[0], _number(words[1].rstrip("%")) if len(words) > 1 else None


class _Extreme:
    """The largest or the smallest value seen, and the cell it is from."""

    def __init__(self, largest: bool) -> None:
        self.largest, self.value, self.cell = largest, None, ""

    def see(self, value: float | None, cell: str) -> None:
        if value is None:
            return
        if self.value is None or (value > self.value if self.largest else value < self.value):
            self.value, self.cell = value, cell


def envelope(
    things: Sequence[Mapping[str, Any]], cells: Iterable[Mapping[str, str]],
    ik_max: Mapping[tuple[str, str], Mapping[str, str]], ik_min: Mapping[tuple[str, str], Mapping[str, str]],
    cover_modes: Iterable[str],
) -> list[dict[str, Any]]:
    """R1: per object and scope, the extremes of the passing cells and the cell each is from.

    A failing cell is left out. ``ik_max`` and ``ik_min`` are the scans of
    E3 by (event, mode). Currents in kA, voltages in p.u.
    """
    cover = set(cover_modes)
    levels = sorted({o["level_kv"] for o in things})
    elements = {o["element"] for o in things if o["loading_of"]}

    def fresh() -> dict[str, Any]:
        return {
            "cells": 0, "vm_min": _Extreme(False), "vm_max": _Extreme(True),
            "loading": {k: _Extreme(True) for k in ("line", "trafo")},
            "named": {e: _Extreme(True) for e in elements},
            "ik_max": {lv: _Extreme(True) for lv in levels},
            "ik_min": {(lv, g): _Extreme(False) for lv in levels for g in (True, False)},
            "ik_min_missing": {(lv, g): 0 for lv in levels for g in (True, False)},
            "converter": {},
        }

    seen = {scope: fresh() for scope in SCOPES}
    for row in cells:
        if row["passed"] != "1":
            continue
        cell, key, grid = cell_id(row), (row["event"], row["mode"]), row["pcc"] != ISLAND
        for scope in SCOPES:
            if scope == "cover_modes" and row["mode"] not in cover:
                continue
            s = seen[scope]
            s["cells"] += 1
            s["vm_min"].see(_number(row["vm_min_pu"]), cell)
            s["vm_max"].see(_number(row["vm_max_pu"]), cell)
            for kind in ("line", "trafo"):
                s["loading"][kind].see(_number(row[f"{kind}_loading_max_percent"]), cell)
                name, percent = _named(row[f"{kind}_loading_detail"])
                if name in s["named"]:
                    s["named"][name].see(percent, cell)
            for lv in levels:
                k = level_key(lv)
                s["ik_max"][lv].see(_number(ik_max.get(key, {}).get(f"ik_max_{k}kv_ka")), cell)
                low = _number(ik_min.get(key, {}).get(f"ik_min_sources_{k}kv_ka"))
                if low is None:
                    s["ik_min_missing"][(lv, grid)] += 1
                was = s["ik_min"][(lv, grid)].cell
                s["ik_min"][(lv, grid)].see(low, cell)
                if s["ik_min"][(lv, grid)].cell != was:
                    s["converter"][(lv, grid)] = _number(ik_min[key].get(f"converter_sum_{k}kv_ka"))

    out = []
    for scope in SCOPES:
        s = seen[scope]
        for o in things:
            lv, rated = o["level_kv"], o["rated_ka"]
            bound = s["loading"][o["loading_of"]] if o["loading_of"] else None
            named = s["named"].get(o["element"]) if o["loading_of"] else None
            row = {
                "scope": scope, **{k: o[k] for k in ("object", "element", "kind", "bus", "level_kv")}, "cells": s["cells"], "rated_current_ka": rated,
                "i_load_max_ka": None if bound is None or bound.value is None else bound.value / 100.0 * rated,
                "i_load_max_cell": "" if bound is None else bound.cell,
                "i_load_max_basis": "同类设备最大负载率 × 本对象额定电流（上界）" if bound is not None else NO_LOAD_CURRENT,
                "i_load_as_worst_element_ka": None if named is None or named.value is None else named.value / 100.0 * rated,
                "i_load_as_worst_element_cell": "" if named is None else named.cell,
                "ik_max_ka": s["ik_max"][lv].value, "ik_max_cell": s["ik_max"][lv].cell,
            }
            for grid, tag in ((True, "grid"), (False, "island")):
                low = s["ik_min"][(lv, grid)]
                row.update({
                    f"ik_min_{tag}_ka": low.value, f"ik_min_{tag}_cell": low.cell,
                    f"ik_min_{tag}_converter_sum_ka": s["converter"].get((lv, grid)) if low.value is not None else None,
                    f"ik_min_{tag}_cells_without_value": s["ik_min_missing"][(lv, grid)],
                })
            row.update({"vm_min_pu": s["vm_min"].value, "vm_min_cell": s["vm_min"].cell, "vm_max_pu": s["vm_max"].value, "vm_max_cell": s["vm_max"].cell})
            out.append(row)
    return out


def severest(rows: Sequence[Mapping[str, Any]], limits_ka: Mapping[str, float], count: int = 5) -> list[dict[str, Any]]:
    """The objects nearest their limits: by Ik max over the rated breaking current, then by their own load current over the rated one."""
    def key(r: Mapping[str, Any]) -> tuple:
        ik = (r["ik_max_ka"] or 0.0) / float(limits_ka[level_key(r["level_kv"])])
        own = (r["i_load_as_worst_element_ka"] or 0.0) / r["rated_current_ka"] if r["rated_current_ka"] else 0.0
        return (-ik, -own, r.get("topology", ""), r["object"])
    ranked = sorted((r for r in rows if r["scope"] == "all_passing"), key=key)
    return [{"topology": r.get("topology", ""), "object": r["object"], "element": r["element"], "level_kv": r["level_kv"],
             "ik_max_over_rated": (r["ik_max_ka"] or 0.0) / float(limits_ka[level_key(r["level_kv"])]), "ik_max_ka": r["ik_max_ka"],
             "i_load_as_worst_element_over_rated": (r["i_load_as_worst_element_ka"] / r["rated_current_ka"]) if r["i_load_as_worst_element_ka"] and r["rated_current_ka"] else None}
            for r in ranked[:count]]


# --------------------------------------------------------------------------- R2


def device_of(criterion: str, detail: str) -> str:
    """The equipment a verdict names: the first word of its detail, without what follows a colon or an ``@``."""
    if criterion == "pcc_power_factor":
        return "PCC"
    text = detail.strip("()")
    if criterion == "voltage":
        text = text.partition(": ")[2] or text
    head = text.split(";")[0].split(" ")[0]
    return head.split(":")[0].split("@")[0] or "-"


def attribution(cells: Iterable[Mapping[str, str]], category: Mapping[str, str], top: int = 10) -> dict[str, Any]:
    """R2: the failing cells counted by binding criterion, device, class of event and state of the grids."""
    counts: Counter[tuple[str, str, str, str]] = Counter()
    by_criterion: Counter[str] = Counter()
    for row in cells:
        if row["passed"] == "1":
            continue
        binding = row["binding"]
        counts[(binding, device_of(binding, row.get(f"{binding}_detail", "")), category[row["event"]], row["availability"])] += 1
        by_criterion[binding] += 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    total = sum(counts.values())
    return {
        "failing_cells": total,
        "by_criterion": dict(sorted(by_criterion.items(), key=lambda kv: (-kv[1], kv[0]))),
        "top": [{"rank": i + 1, "criterion": k[0], "device": k[1], "event_class": k[2], "availability": k[3], "cells": n, "share": n / total if total else None}
                for i, (k, n) in enumerate(ranked[:top])],
    }


def verdicts(path: str | Path) -> dict[tuple[str, str], bool]:
    """Pass or fail of every cell of a ``matrix.csv``."""
    found: dict[tuple[str, str], bool] = {}
    with open(path, encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream)
        modes = [name.rstrip("*") for name in next(reader)[6:]]
        for line in reader:
            for mode, text in zip(modes, line[6:]):
                if text:
                    found[(line[0], mode)] = text.startswith("P")
    return found


def won_back(base: Mapping[Hashable, bool], variant: Mapping[Hashable, bool]) -> dict[str, int]:
    """Cells a change wins back (failing before, passing after) and loses (the other way)."""
    return {
        "cells_won_back": sum(1 for k, ok in variant.items() if ok and base.get(k) is False),
        "cells_lost": sum(1 for k, ok in variant.items() if not ok and base.get(k) is True),
    }


def levers(e3_directory: Path, work: Path, sensitivity_rows: Sequence[Mapping[str, str]], topologies: Sequence[str]) -> list[dict[str, Any]]:
    """R2: per single change of E5 and topology, cells won back, change of coverage and of exposure, whether the order moves.

    The changes are ``sensitivity.cases`` as E5 ran them; a change that
    leaves no matrix (motor starting, droop) wins no cell by construction.
    """
    base = {t: verdicts(e3_directory / t / "matrix.csv") for t in topologies}
    out = []
    for line in sensitivity_rows:
        for t in topologies:
            row = {"case": line["case"], "variant": line["variant"], "method": line["method"], "topology": t, "cells_won_back": None, "cells_lost": None,
                   "change_of_scenarios_covered": _number(line.get(f"{t}_change_of_scenarios_covered")),
                   "change_of_coverage": _number(line.get(f"{t}_change_of_coverage")),
                   "change_of_weighted_exposure_h": _number(line.get(f"{t}_change_of_weighted_exposure_h")),
                   "order": line["order"], "order_changed": line["order_changed"], "note": ""}
            matrix = work / line["case"] / line["variant"] / t / "matrix.csv"
            if matrix.is_file():
                row.update(won_back(base[t], verdicts(matrix)))
            else:
                row["note"] = "该改动不改矩阵（只重做电动机起动或下垂潮流）"
            out.append(row)
    return out


# --------------------------------------------------------------------------- R3


def screen(ik_min_ka: float | None, i_load_max_ka: float | None, min_ratio: float) -> tuple[float | None, str]:
    """R3: the ratio of the lowest fault current to the highest load current, and what it means."""
    if ik_min_ka is None:
        return None, NO_DATA
    if i_load_max_ka is None or i_load_max_ka <= 0.0:
        return None, NO_LOAD_CURRENT
    ratio = ik_min_ka / i_load_max_ka
    return ratio, NOT_VIABLE if ratio < min_ratio else VIABLE


def protection_screen(
    things: Sequence[Mapping[str, Any]], cells: Iterable[Mapping[str, str]], ik_min: Mapping[tuple[str, str], Mapping[str, str]],
    modes: Mapping[str, str], min_ratio: float,
) -> list[dict[str, Any]]:
    """R3 per object and mode. ``modes`` gives the PCC state of each mode.

    The end of the protected zone is the bus of the object (confirmed
    2026-12-09), read at the resolution of the stored scan: the lowest
    current of the voltage-fed sources at any bus of that level, over the
    events the mode is allowed in. The load current is the largest loading
    of the object's kind in the passing cells of the mode times its rated
    current. Both err to the safe side.
    """
    loading: dict[tuple[str, str], _Extreme] = {}
    for row in cells:
        if row["passed"] != "1":
            continue
        for kind in ("line", "trafo"):
            loading.setdefault((row["mode"], kind), _Extreme(True)).see(_number(row[f"{kind}_loading_max_percent"]), cell_id(row))
    lowest: dict[tuple[str, str], _Extreme] = {}
    missing: Counter[tuple[str, str]] = Counter()
    allowed: set[str] = set()
    for (event, mode), row in ik_min.items():
        if row["allowed"] != "1":
            continue
        allowed.add(mode)
        for o_level in {level_key(o["level_kv"]) for o in things}:
            value = _number(row.get(f"ik_min_sources_{o_level}kv_ka"))
            lowest.setdefault((mode, o_level), _Extreme(False)).see(value, event)
            missing[(mode, o_level)] += value is None  # no voltage-fed source at that level: converters only, or the level out of operation
    out = []
    for mode in sorted(allowed):
        for o in things:
            low = lowest[(mode, level_key(o["level_kv"]))]
            high = loading.get((mode, o["loading_of"])) if o["loading_of"] else None
            current = None if high is None or high.value is None else high.value / 100.0 * o["rated_ka"]
            ratio, flag = screen(low.value, current, min_ratio)
            out.append({"mode": mode, "pcc": modes[mode], "grid_state": "离网" if modes[mode] == ISLAND else "并网",
                        **{k: o[k] for k in ("object", "element", "kind", "bus", "level_kv")},
                        "ik_min_ka": low.value, "ik_min_event": low.cell, "events_without_ik_min": missing[(mode, level_key(o["level_kv"]))], "i_load_max_ka": current, "i_load_max_cell": "" if high is None else high.cell,
                        "ratio": ratio, "min_ratio": min_ratio, "flag": flag})
    return out


# --------------------------------------------------------------------------- R4


def shortest_sequence(start: Mapping[str, bool], goal: Mapping[str, bool], legal: Callable[[Mapping[str, bool]], bool]) -> list[tuple[str, bool]] | None:
    """The fewest single switch operations from ``start`` to ``goal`` with every state between legal; ``None`` if there is none.

    Breadth first over the switches of ``start``. Among sequences of the
    same length the one that opens before it closes, switches in order of
    their names, is found first.
    """
    names = sorted(start)
    first, last = tuple(start[n] for n in names), tuple(goal[n] for n in names)
    if first == last:
        return []
    came: dict[tuple[bool, ...], tuple[tuple[bool, ...], int] | None] = {first: None}
    queue = deque([first])
    while queue:
        here = queue.popleft()
        steps = [i for i in range(len(names)) if here[i]] + [i for i in range(len(names)) if not here[i]]  # opening first
        for i in steps:
            there = here[:i] + (not here[i],) + here[i + 1:]
            if there in came or (there != last and not legal(dict(zip(names, there)))):
                continue
            came[there] = (here, i)
            if there == last:
                path = []
                while came[there] is not None:
                    there, i = came[there]  # type: ignore[misc]
                    path.append((names[i], not there[i]))
                return path[::-1]
            queue.append(there)
    return None


def transition_graph(network: NetworkModel, cover: Sequence[Any], config: Mapping[str, Any]) -> dict[str, Any]:
    """R4: the modes of a cover as nodes; per ordered pair the switches that differ and a legal sequence.

    A state is the positions of the ties, the PCC breakers and the breakers
    of the earthing transformers. The earthing breakers of a mode are where
    the earthing interlock puts them with nothing out of service. A state
    between is legal if no interlock rule of ``config["interlocks"]`` fires
    and at most one PCC breaker is closed; what the earthing is in that
    state is recorded, not judged (framework 7.4: the moment without an
    earthing source when going off grid is accepted).
    """
    earthing = [z.switch for z in network.of_kind("earthing_transformer")]

    def look(switches: Mapping[str, bool]):
        state = network.initial_state({k: v for k, v in switches.items() if k not in earthing}, config=config)
        try:
            return analyse(network, state.switches, {}, NO_EVENT, config)
        except ValueError:  # more than one PCC breaker closed
            return None

    def legal(switches: Mapping[str, bool]) -> bool:
        found = look(switches)
        return found is not None and not found.violations

    def earthing_note(switches: Mapping[str, bool]) -> str:
        found = look(switches)
        wanted = {z: found.switches[z] for z in earthing}
        return "接地符合联锁" if all(switches[z] == wanted[z] for z in earthing) else "接地过渡态（" + "，".join(f"{z} 应{'合' if wanted[z] else '分'}" for z in earthing if switches[z] != wanted[z]) + "）"

    full = {}
    for mode in cover:
        found = look({**mode.switches, **{z: False for z in earthing}})
        full[mode.id] = {**{k: bool(v) for k, v in mode.switches.items()}, **{z: bool(found.switches[z]) for z in earthing}}
    nodes = [{"mode": m.id, "pcc": m.pcc, **{k: int(v) for k, v in sorted(full[m.id].items())}} for m in cover]
    edges = []
    for a in cover:
        for b in cover:
            if a.id == b.id:
                continue
            differ = sorted(k for k in full[a.id] if full[a.id][k] != full[b.id][k])
            path = shortest_sequence(full[a.id], full[b.id], legal)
            state, notes = dict(full[a.id]), []
            for name, closed in (path or [])[:-1]:
                state[name] = closed
                notes.append(earthing_note(state))
            edges.append({
                "from": a.id, "to": b.id, "switches_that_differ": len(differ), "which": ";".join(differ),
                "steps": None if path is None else len(path),
                "sequence": NO_PATH if path is None else " → ".join(f"{'合' if closed else '分'} {name}" for name, closed in path),
                "states_between": " | ".join(notes), "transient_check": "待校核",
            })
    return {"nodes": nodes, "edges": edges, "switches": sorted(next(iter(full.values())))}


def state_table(criteria_rows: Sequence[Mapping[str, str]], config: Mapping[str, Any], grid_availability: str) -> list[dict[str, Any]]:
    """R4: the operating state of step 1 (grid connected or islanded, as the sections write it) against the mode of the criteria table, nothing out of service."""
    out = []
    states = [(s, "并网", grid_availability) for s in config["scenario"]["grid_connected_states"]] + [(s, "离网", a) for s in config["scenario"]["island_states"] for a in config["scenario"]["island_availability"]]
    for state, name, availability in states:
        for row in criteria_rows:
            if row["availability"] == availability and row["event"] == "NONE":
                out.append({"state": state, "meaning": name, "availability": availability, "order": row["order"], "mode": row["mode"], "pcc": row["pcc"], "sections": row["sections"], "of_sections": row["of_sections"]})
    return out


def draw(graph: Mapping[str, Any]) -> str:
    """The graph as an SVG: the modes on a circle, one line per pair with the number of switches."""
    nodes = graph["nodes"]
    n, size, radius = len(nodes), 520, 170
    at = {node["mode"]: (size / 2 + radius * math.sin(2 * math.pi * i / n), size / 2 - radius * math.cos(2 * math.pi * i / n)) for i, node in enumerate(nodes)}
    steps = {(e["from"], e["to"]): e for e in graph["edges"]}
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" font-family="sans-serif" font-size="13">', f'<rect width="{size}" height="{size}" fill="white"/>']
    for (a, b), e in steps.items():
        if a > b:
            continue
        back = steps[(b, a)]
        ok = e["steps"] is not None and back["steps"] is not None
        (x1, y1), (x2, y2) = at[a], at[b]
        parts.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{"#333" if ok else "#c00"}" stroke-width="2"{"" if ok else " stroke-dasharray=\"6 4\""}/>')
        label = f'{e["switches_that_differ"]} 个开关' if ok else f'{e["switches_that_differ"]} 个开关，{NO_PATH}'
        parts.append(f'<text x="{(x1 + x2) / 2:.1f}" y="{(y1 + y2) / 2 - 6:.1f}" text-anchor="middle" fill="#333">{label}</text>')
    for node in nodes:
        x, y = at[node["mode"]]
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="38" fill="#eef3f8" stroke="#345" stroke-width="1.5"/>')
        parts.append(f'<text x="{x:.1f}" y="{y - 3:.1f}" text-anchor="middle" font-weight="bold">{node["mode"]}</text>')
        parts.append(f'<text x="{x:.1f}" y="{y + 14:.1f}" text-anchor="middle">{node["pcc"]}</text>')
    return "\n".join(parts + ["</svg>"]) + "\n"


# --------------------------------------------------------------------------- R5


def mode_of(criteria_rows: Sequence[Mapping[str, str]], availability: str, section: str) -> str | None:
    """The mode the criteria table gives a section with nothing out of service: the first row, in the table's order, that holds it."""
    for row in criteria_rows:
        if row["availability"] == availability and row["event"] == "NONE" and row["mode"] and (row["section_ids"] == "全部" or section in row["section_ids"].split(";")):
            return row["mode"]
    return None


def annual_losses(
    sections: Sequence[Mapping[str, str]], criteria_rows: Sequence[Mapping[str, str]], cells: Mapping[tuple[str, str], Mapping[str, str]],
    config: Mapping[str, Any], grid_availability: str,
) -> dict[str, Any]:
    """R5: losses of every section with nothing out of service times the hours it stands for, summed by group of sections.

    The state of the grids is the section's own (``grid_availability`` for
    a grid-connected one, the island availability for an islanded one) and
    the mode the one of the criteria table. A group of sections is one
    year (``group`` of the section table); years are not added together.
    """
    island = set(config["scenario"]["island_states"])
    rows, energy, hours = [], Counter(), Counter()
    for s in sections:
        availability = config["scenario"]["island_availability"][0] if s["state"] in island else grid_availability
        mode = mode_of(criteria_rows, availability, s["section_id"])
        cell = cells.get((f"{s['section_id']}|{availability}|NONE", mode)) if mode else None
        loss = _number(cell["loss_mw"]) if cell and cell["passed"] == "1" else None
        weight = float(s["weight_h"])
        rows.append({"section": s["section_id"], "group": s["group"], "state": s["state"], "availability": availability, "mode": mode or "", "weight_h": weight,
                     "loss_mw": loss, "loss_mwh": None if loss is None else loss * weight,
                     "note": "" if loss is not None else ("判据表没有给方式" if not mode else "该格子不通过或没有潮流解")})
        if loss is not None:
            energy[s["group"]] += loss * weight
            hours[s["group"]] += weight
    groups = sorted({s["group"] for s in sections if float(s["weight_h"]) > 0.0})
    return {
        "sections": rows,
        "by_group": {g: {"loss_mwh": energy[g], "hours": hours[g], "hours_of_the_group": sum(float(s["weight_h"]) for s in sections if s["group"] == g)} for g in groups},
        "weighted_sections_without_a_loss": sorted(r["section"] for r in rows if r["loss_mw"] is None and r["weight_h"] > 0.0),
    }


# --------------------------------------------------------------------------- run


def _by_event_mode(path: Path) -> dict[tuple[str, str], dict[str, str]]:
    return {(r["event"], r["mode"]): r for r in _rows(path)}


def run(
    e3_directory: str | Path, e4_directory: str | Path, e5_directory: str | Path | None, e5_work: str | Path | None,
    cases_root: str | Path, sections_root: str | Path, out_directory: str | Path, *,
    config: Mapping[str, Any] | None = None, topologies: Sequence[str] = TOPOLOGIES,
) -> dict[str, Any]:
    """R1 to R5 from the outputs of E3 (``cells.csv`` included), E4 and E5; writes the tables and ``summary.json``."""
    config = config_module.load() if config is None else config
    rule = config["reuse"]
    e3_directory, e4_directory, out = Path(e3_directory), Path(e4_directory), Path(out_directory)
    from . import sc_factor
    sc_factor.factor_of_run(e3_directory, config)  # the E3 run is one of this configuration
    best = json.loads((e4_directory / "summary.json").read_text(encoding="utf-8"))["best_topology"]
    sections = _rows(Path(sections_root) / WEIGHTS_FILE)
    grid_availability = rule["r5"]["grid_connected_availability"]
    limits = config["short_circuit"]["ik_max_ka"]

    summary: dict[str, Any] = {"r1": {}, "r2": {"attribution": {}}, "r3": {}, "r5": {}}
    r1_rows, r2_rows, r3_rows, r5_rows, r5_sections = [], [], [], [], []
    used: list[Path] = []
    for t in topologies:
        base = Path(cases_root) / TOPOLOGY_DIR / t
        data = read_network(base / "network.json", config)
        network = NetworkModel(data, config)
        modes = {m.id: m for m in read_modes(base / "modes.csv", network.pcc_switches)}
        category = {e.id: e.category for e in read_events(base / "n1.csv")}
        cells = _rows(e3_directory / t / "cells.csv")
        ik_max, ik_min = _by_event_mode(e3_directory / t / "ik_max.csv"), _by_event_mode(e3_directory / t / "ik_min.csv")
        cover = [r["mode"] for r in _rows(e4_directory / t / "cover.csv")]
        table = _rows(e4_directory / t / "criteria_table.csv")
        used += [e3_directory / t / n for n in ("cells.csv", "matrix.csv", "ik_max.csv", "ik_min.csv")] + [e4_directory / t / n for n in ("cover.csv", "criteria_table.csv")]
        things = objects(data)

        rows = [{"topology": t, **r} for r in envelope(things, cells, ik_max, ik_min, cover)]
        r1_rows += rows
        summary["r1"][t] = {"objects": len(things), "cells_all_passing": rows[0]["cells"], "cells_cover_modes": next(r["cells"] for r in rows if r["scope"] == "cover_modes"), "cover_modes": cover}

        found = attribution(cells, category, int(rule["r2"]["top"]))
        summary["r2"]["attribution"][t] = found
        r2_rows += [{"topology": t, **r} for r in found["top"]]

        screened = [{"topology": t, **r} for r in protection_screen(things, cells, ik_min, {m: modes[m].pcc for m in modes}, float(rule["r3"]["min_ratio"]))]
        r3_rows += screened
        summary["r3"][t] = {
            state: {
                "objects_with_a_ratio": len({r["object"] for r in screened if r["grid_state"] == state and r["ratio"] is not None}),
                "objects_not_viable": len({r["object"] for r in screened if r["grid_state"] == state and r["flag"] == NOT_VIABLE}),
                "objects_not_viable_in_cover_modes": len({r["object"] for r in screened if r["grid_state"] == state and r["flag"] == NOT_VIABLE and r["mode"] in cover}),
                "rows_without_data": sum(r["grid_state"] == state and r["flag"] == NO_DATA for r in screened),
                "rows_with_events_without_ik_min": sum(r["grid_state"] == state and r["events_without_ik_min"] > 0 for r in screened),
                "lowest_ratio": min((r["ratio"] for r in screened if r["grid_state"] == state and r["ratio"] is not None), default=None),
            } for state in ("并网", "离网")
        }

        losses = annual_losses(sections, table, {(c["scenario"], c["mode"]): c for c in cells if c["event"] == "NONE"}, config, grid_availability)
        r5_sections += [{"topology": t, **r} for r in losses["sections"]]
        r5_rows += [{"topology": t, "group": g, **v} for g, v in losses["by_group"].items()]
        summary["r5"][t] = {"by_group": losses["by_group"], "weighted_sections_without_a_loss": losses["weighted_sections_without_a_loss"]}

        if t == best:
            graph = transition_graph(network, [modes[m] for m in cover], config)
            states = state_table(table, config, grid_availability)
            _write(out / "r4" / "nodes.csv", graph["nodes"])
            _write(out / "r4" / "edges.csv", graph["edges"])
            _write(out / "r4" / "state_to_mode.csv", states)
            (out / "r4" / "graph.svg").write_text(draw(graph), encoding="utf-8")
            pairs = {tuple(sorted((e["from"], e["to"]))) for e in graph["edges"]}
            without = {tuple(sorted((e["from"], e["to"]))) for e in graph["edges"] if e["steps"] is None}
            summary["r4"] = {"topology": t, "modes": cover, "switches": graph["switches"], "pairs": len(pairs), "pairs_without_a_legal_path": len(without),
                             "ordered_pairs_without_a_legal_path": sum(e["steps"] is None for e in graph["edges"]), "state_to_mode": states}

    summary["r1"]["severest"] = severest(r1_rows, limits)
    lever_note = "E5 的输出目录或变体矩阵目录没有给出，杠杆部分未做"
    if e5_directory is not None and e5_work is not None:
        sensitivity = Path(e5_directory) / "sensitivity.csv"
        found = levers(e3_directory, Path(e5_work), _rows(sensitivity), topologies)
        _write(out / "r2_levers.csv", found)
        used.append(sensitivity)
        lever_note = "改动清单取 sensitivity.cases（E5 的九项假设扰动，2026-12-09 确认复用）"
        summary["r2"]["levers"] = found
        summary["r2"]["lever_matrices"] = provenance.hash_files(e5_work, sorted(Path(e5_work).glob("*/*/*/matrix.csv")))
    summary["r2"]["levers_note"] = lever_note

    _write(out / "r1_envelope.csv", r1_rows)
    _write(out / "r2_attribution.csv", r2_rows)
    _write(out / "r3_protection_screen.csv", r3_rows)
    _write(out / "r5_annual_losses.csv", r5_rows)
    _write(out / "r5_sections.csv", r5_sections)
    summary.update(provenance.manifest(
        inputs={
            "e3": {"files": provenance.hash_files(e3_directory, [p for p in used if e3_directory in p.parents])},
            "e4": {"files": provenance.hash_files(e4_directory, [p for p in used if e4_directory in p.parents] + [e4_directory / "summary.json"])},
            **({"e5": {"files": provenance.hash_files(e5_directory, [Path(e5_directory) / "sensitivity.csv"])}} if e5_directory is not None and e5_work is not None else {}),
            "cases": {"commit": provenance.git_commit(cases_root)},
            "sections": {"commit": provenance.git_commit(sections_root), "files": provenance.hash_files(sections_root, [Path(sections_root) / WEIGHTS_FILE])},
        },
        config_snapshot=config_module.snapshot(dict(config)),
        extra={"study": "R reuse of the stored results: envelope, attribution and levers, protection pre-screen, mode transitions, annual losses", "basis": provenance.basis(), "best_topology": best},
    ))
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return summary
