"""E4: minimum mode cover, ranking, the tie criteria table, both indices, motor starting (framework 9.4).

Everything but the motor-start check is a pure function of the matrices of
E3 (``<T>/matrix.csv``) and the input tables, so the two deliverables can be
reproduced from the stored matrices without solving anything again.
"""

from __future__ import annotations

import csv
import json
from collections import Counter
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import config as config_module
from . import motor, provenance
from .cover import Cover, greedy_assignment, minimum_cover
from .inputs import (
    SECTIONS_FILE, START_SECTIONS_FILE, TOPOLOGIES, TOPOLOGY_DIR, WEIGHTS_FILE, Mode, Scenario, dispatch_matches,
    read_availability, read_events, read_json, read_modes, read_network, read_sections, read_start_sections, read_weights,
)
from .kernel import Kernel
from .matrix import Matrix
from .model import NetworkModel
from .topology import NO_EVENT
from .topology import analyse as topology_after

BUS_FAULT = "母线故障"
NORMAL = "正常"
WITH_GRID = "有外网"
WITHOUT_GRID = "无外网"


class Stored:
    """A survival matrix as E3 wrote it: who passes, with what margin, and what binds a failure."""

    def __init__(self, path: str | Path, keep=lambda row, mode: True) -> None:
        """``keep(row, mode)`` says whether a cell counts; one it rejects is as if the mode were not allowed there."""
        self.rows: list[dict[str, str]] = []
        self.passes: dict[tuple[str, str], bool] = {}
        self.margins: dict[tuple[str, str], float | None] = {}
        self.binding: dict[tuple[str, str], str] = {}
        with open(path, encoding="utf-8", newline="") as stream:
            reader = csv.reader(stream)
            head = next(reader)
            meta, self.modes = head[:6], [name.rstrip("*") for name in head[6:]]
            for line in reader:
                row = dict(zip(meta, line[:6]))
                self.rows.append(row)
                for mode, text in zip(self.modes, line[6:]):
                    if not text or not keep(row, mode):
                        continue
                    verdict, _, margin = text.partition("|")
                    key = (row["scenario"], mode)
                    self.passes[key] = verdict == "P"
                    self.margins[key] = float(margin) if margin else None
                    if verdict != "P":
                        self.binding[key] = verdict[2:]
        self.scenarios = [r["scenario"] for r in self.rows]


def scenario_class(category: str, availability: str, config: Mapping[str, Any]) -> str:
    grid = "无外网" if availability in config["scenario"]["island_availability"] else "有外网"
    return f"{category}|{grid}"


def cell_filter(topology: str, cases_root: str | Path, config: Mapping[str, Any]):
    """Which cells count towards the cover (``cover.island_mode_when_grid_available``).

    ``allowed`` is the rule of README v1.6, 5.2: an off-grid mode may be taken
    in any grid state. ``excluded`` leaves the off-grid modes out wherever a
    grid is available.
    """
    if config["cover"]["island_mode_when_grid_available"] == "allowed":
        return lambda row, mode: True
    base = Path(cases_root) / TOPOLOGY_DIR / topology
    network = NetworkModel(read_network(base / "network.json", config), config)
    pcc = {m.id: m.pcc for m in read_modes(base / "modes.csv", network.pcc_switches)}
    island = set(config["scenario"]["island_availability"])
    return lambda row, mode: pcc[mode] != "ISLAND" or row["availability"] in island


def keep_grid_connected(topology: str, stored: Stored, cases_root: str | Path, config: Mapping[str, Any]) -> dict[str, int]:
    """With a grid, a scenario a grid-connected mode passes is not left to an off-grid mode (``cover.when_grid_available``).

    Framework v1.8, 8.1: where a grid is available and at least one
    grid-connected mode passes, the off-grid modes do not count for that
    scenario: their cells are taken out of ``stored``, as if those modes were
    not allowed there. Where no grid-connected mode passes, the off-grid modes
    stay. The cover, both indices and the criteria table then read the same
    cells. Returns how many scenarios with a grid fall on either side.
    """
    counts = {"scenarios_with_grid": 0, "grid_connected_mode_passes": 0, "off_grid_modes_only": 0, "no_mode": 0}
    if config["cover"]["when_grid_available"] == "any_passing_mode":
        return counts
    base = Path(cases_root) / TOPOLOGY_DIR / topology
    network = NetworkModel(read_network(base / "network.json", config), config)
    pcc = {m.id: m.pcc for m in read_modes(base / "modes.csv", network.pcc_switches)}
    off_grid = [m for m in stored.modes if pcc[m] == "ISLAND"]
    connected = [m for m in stored.modes if pcc[m] != "ISLAND"]
    island = set(config["scenario"]["island_availability"])
    for row in stored.rows:
        if row["availability"] in island:
            continue
        s = row["scenario"]
        counts["scenarios_with_grid"] += 1
        if any(stored.passes.get((s, m)) for m in connected):
            counts["grid_connected_mode_passes"] += 1
            for m in off_grid:
                for cells in (stored.passes, stored.margins, stored.binding):
                    cells.pop((s, m), None)
        elif any(stored.passes.get((s, m)) for m in off_grid):
            counts["off_grid_modes_only"] += 1
        else:
            counts["no_mode"] += 1
    return counts


def analyse(topology: str, stored: Stored, cases_root: str | Path, weights: Mapping[str, float], config: Mapping[str, Any], dispatch: Mapping[str, Mapping[str, float]] | None = None) -> dict[str, Any]:
    """Cover, coverage by class, both indices and the inherent gaps of one topology."""
    base = Path(cases_root) / TOPOLOGY_DIR / topology
    network = NetworkModel(read_network(base / "network.json", config), config)
    modes = {m.id: m for m in read_modes(base / "modes.csv", network.pcc_switches)}
    category = {e.id: e.category for e in read_events(base / "n1.csv")}
    info = {r["scenario"]: r for r in stored.rows}

    def distance(a: str, b: str) -> int:
        return sum(modes[a].switches[s] != modes[b].switches[s] for s in modes[a].switches)

    normal = frozenset(s for s in stored.scenarios if category[info[s]["event"]] == NORMAL)
    off_grid = set(config["scenario"]["island_availability"])
    without = frozenset(s for s in stored.scenarios if info[s]["availability"] in off_grid)
    groups = None
    if config["cover"]["base_mode"] == "per_grid_state":
        # with a grid the base mode is a grid-connected one; without, an off-grid one (confirmed 2026-12-08)
        groups = [(WITH_GRID, frozenset(stored.scenarios) - without, frozenset(m for m in stored.modes if modes[m].pcc != "ISLAND")),
                  (WITHOUT_GRID, without, frozenset(m for m in stored.modes if modes[m].pcc == "ISLAND"))]
    cover = minimum_cover(stored.scenarios, stored.modes, stored.passes, normal_rows=normal, distance=distance, margins=stored.margins, groups=groups)
    bases = dict(cover.bases) if groups else {WITH_GRID: cover.base, WITHOUT_GRID: cover.base}
    events = {e.id: e for e in read_events(base / "n1.csv")}
    with_event = [info[s] for s in stored.scenarios if s in cover.covered and s not in normal]
    retained = retained_source_capacity(network, [modes[m] for m in cover.columns], events, with_event, stored.passes, config)
    supplied = None if dispatch is None else uninterrupted_load(network, [modes[m] for m in cover.columns], events, with_event, stored.passes, dispatch, config)

    classes: dict[str, dict[str, Any]] = {}
    exposure = 0.0
    uncovered = []
    for s in stored.scenarios:
        row = info[s]
        name = scenario_class(category[row["event"]], row["availability"], config)
        entry = classes.setdefault(name, {"scenarios": 0, "covered": 0, "uncovered_weight_h": 0.0})
        entry["scenarios"] += 1
        if s in cover.covered:
            entry["covered"] += 1
        else:
            hours = weights[row["section"]]
            entry["uncovered_weight_h"] += hours
            exposure += hours
            binding = Counter(stored.binding[(s, m)] for m in stored.modes if (s, m) in stored.binding)
            uncovered.append({"scenario": s, "section": row["section"], "availability": row["availability"], "event": row["event"],
                              "dispatch": row["dispatch"], "weight_h": hours, "binding": ";".join(f"{k}:{v}" for k, v in sorted(binding.items()))})
    for entry in classes.values():
        entry["coverage"] = entry["covered"] / entry["scenarios"]
    # level 1 of the ranking: bus faults, with a grid only or in any grid state (``cover.bus_fault_class``)
    any_grid = config["cover"]["bus_fault_class"] == "any_grid_state"
    fault = [s for s in stored.scenarios if category[info[s]["event"]] == BUS_FAULT and (any_grid or s not in without)]
    rest = [s for s in stored.scenarios if s not in set(fault)]
    return {
        "modes": [
            {"mode": m, "pcc": modes[m].pcc, "legal_before_contingency": modes[m].legal_before_contingency,
             "switches": {k: int(v) for k, v in sorted(modes[m].switches.items())},
             "base_of": ";".join(g for g, b in bases.items() if b == m),
             "switches_from_base_with_grid": distance(bases[WITH_GRID], m) if bases[WITH_GRID] is not None else "",
             "switches_from_base_without_grid": distance(bases[WITHOUT_GRID], m) if bases[WITHOUT_GRID] is not None else "",
             "scenarios_covered": sum(bool(stored.passes.get((s, m))) for s in stored.scenarios)}
            for m in cover.columns
        ],
        "base_mode": bases[WITH_GRID],
        "base_modes": bases,
        "switch_count_by_grid_state": dict(cover.switches_by_group),
        "scenarios_bus_fault_class": len(fault),
        "mode_count": len(cover.columns),
        "optimal_sets_of_this_size": cover.optimal_sets,
        "base_mode_normal_scenarios": cover.base_normal_rows,
        "switch_count": cover.switch_count,
        "margin": cover.margin,
        "retained_source_capacity": retained,
        "uninterrupted_load": supplied,
        "scenarios": len(stored.scenarios),
        "scenarios_covered": len(cover.covered),
        "coverage": len(cover.covered) / len(stored.scenarios),
        "coverage_bus_fault": sum(s in cover.covered for s in fault) / len(fault),
        "coverage_other": sum(s in cover.covered for s in rest) / len(rest),
        "coverage_by_class": dict(sorted(classes.items())),
        "weighted_exposure_h": exposure,
        "uncovered": uncovered,
    }


def retained_source_capacity(network: NetworkModel, cover_modes: Sequence[Any], events: Mapping[str, Any], rows: Sequence[Mapping[str, str]], passes: Mapping[tuple[str, str], bool], config: Mapping[str, Any]) -> float | None:
    """How much of the sources is still on live buses after an event (``cover.retained_source_capacity``).

    For a covered scenario with an event: the rated power of the sources of
    the configured kinds whose bus has voltage after the event and its
    automatic actions, as a share of the rated power of all of them, in the
    mode of the cover that passes and keeps most. The mean over those
    scenarios. It depends on the mode and the event, not on the section: a
    source counts with its rating whether it is dispatched or not.
    """
    rule = config["cover"]["retained_source_capacity"]
    sources = [e for e in network.of_kind(*rule["kinds"]) if e.sn_mva]
    total = sum(e.sn_mva for e in sources)
    share: dict[tuple[str, str], float] = {}

    def kept(mode: Any, event: str) -> float:
        if (mode.id, event) not in share:
            topo = topology_after(network, network.initial_state(mode.switches, config=config).switches, {}, events[event], config)
            share[mode.id, event] = sum(e.sn_mva for e in sources if topo.energized(e.bus)) / total
        return share[mode.id, event]

    values = []
    for row in rows:
        here = [kept(m, row["event"]) for m in cover_modes if passes.get((row["scenario"], m.id))]
        if here:
            values.append(max(here))
    return sum(values) / len(values) if values else None


def uninterrupted_load(network: NetworkModel, cover_modes: Sequence[Any], events: Mapping[str, Any], rows: Sequence[Mapping[str, str]], passes: Mapping[tuple[str, str], bool], dispatch: Mapping[str, Mapping[str, float]], config: Mapping[str, Any]) -> float | None:
    """How much of the load is supplied without a break through an event (``cover.uninterrupted_load``).

    For a covered scenario with an event: the active power of the loads
    and motors of the section whose bus has voltage after the event and
    its automatic actions from a source that was there before it, as a
    share of the active power of all of them, in the mode of the cover
    that passes and keeps most. A load in an island that a generator
    started by the event brings back is interrupted (the generator has
    to start first), and so is a load left without voltage. A generator
    the mode starts with everything in service is no break. The mean over
    those scenarios.
    """
    demand = [e for e in network.of_kind(*config["cover"]["uninterrupted_load"]["kinds"])]
    share: dict[tuple[str, str, str], float | None] = {}

    def kept(mode: Any, row: Mapping[str, str]) -> float | None:
        key = (mode.id, row["event"], row["section"])
        if key not in share:
            power = dispatch[row["section"]]
            switches = network.initial_state(mode.switches, config=config).switches
            before = set(topology_after(network, switches, power, NO_EVENT, config).started)
            topo = topology_after(network, switches, power, events[row["event"]], config)
            total = sum(-float(power.get(e.id, 0.0)) for e in demand)

            def supplied(bus: str) -> bool:
                island = topo.island_of(bus)
                if island is None or not island.energized:
                    return False
                return not (island.reference[0] == "generator" and island.reference[1] in topo.started and island.reference[1] not in before)

            share[key] = None if total <= 0.0 else sum(-float(power.get(e.id, 0.0)) for e in demand if supplied(e.bus)) / total
        return share[key]

    values = []
    for row in rows:
        here = [v for v in (kept(m, row) for m in cover_modes if passes.get((row["scenario"], m.id))) if v is not None]
        if here:
            values.append(max(here))
    return sum(values) / len(values) if values else None


LEVELS = ("母线故障类覆盖率", "其余场景覆盖率", "不间断供电负荷比例", "方式数", "切换开关数", "事故后保留电源容量", "裕度", "名称")


def rank(results: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The order of the framework, section 8.2, by equal-weight coverage: seven levels.

    The retained source capacity stands before the margin (decided
    2026-12-08) and the share of the load supplied without a break after
    the coverage (decided 2026-12-09). A result without that share (no
    section data given to :func:`analyse`) ties on its level.
    """
    def high(value: float | None) -> float:
        return -(value if value is not None else float("-inf"))

    def key(name: str) -> tuple:
        r = results[name]
        # compared to six decimals: the share is a ratio of sums of ratings, the same network must give the same number
        kept, supplied = r.get("retained_source_capacity"), r.get("uninterrupted_load")
        return (-r["coverage_bus_fault"], -r["coverage_other"], high(None if supplied is None else round(supplied, 6)), r["mode_count"], r["switch_count"], high(None if kept is None else round(kept, 6)), high(r["margin"]), name)

    ordered = sorted(results, key=key)
    out = []
    for position, name in enumerate(ordered, 1):
        r = results[name]
        decided = ""
        if position > 1:
            previous = key(ordered[position - 2])
            level = next(i for i, (a, b) in enumerate(zip(previous, key(name))) if a != b)
            decided = LEVELS[level]
        out.append({"rank": position, "topology": name, "coverage_bus_fault": r["coverage_bus_fault"], "coverage_other": r["coverage_other"],
                    "uninterrupted_load": r.get("uninterrupted_load"),
                    "mode_count": r["mode_count"], "switch_count": r["switch_count"], "retained_source_capacity": r.get("retained_source_capacity"), "margin": r["margin"],
                    "weighted_exposure_h": r["weighted_exposure_h"], "separated_from_previous_by": decided})
    return out


def criteria_table(topology: str, stored: Stored, result: Mapping[str, Any], cases_root: str | Path, config: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Grid availability x event -> the mode to take, of the cover (README v1.6, section 7).

    Where one mode does not serve every section of a class, the class is
    split: the mode that covers most sections first, then the next for the
    sections left over, each with the sections it takes.
    """
    base = Path(cases_root) / TOPOLOGY_DIR / topology
    availability = read_availability(base.parent / "grid_availability.json")
    chosen = [m["mode"] for m in result["modes"]]
    by_id = {m["mode"]: m for m in result["modes"]}
    table = []
    groups: dict[tuple[str, str], list[dict[str, str]]] = {}
    for row in stored.rows:
        groups.setdefault((row["availability"], row["event"]), []).append(row)
    for (state, event), rows in groups.items():
        allowed = [m for m in chosen if by_id[m]["pcc"] in availability[state]]
        scenarios = [r["scenario"] for r in rows]
        section = {r["scenario"]: r["section"] for r in rows}
        if config["cover"]["criteria_table_order"] == "grid_connected_first":
            # with a grid the grid-connected modes come first; an off-grid mode only takes what none of them covers
            taken = greedy_assignment(scenarios, [m for m in allowed if by_id[m]["pcc"] != "ISLAND"], stored.passes)
            left_over = [s for s in scenarios if not any(s in c for _, c in taken)]
            taken += greedy_assignment(left_over, [m for m in allowed if by_id[m]["pcc"] == "ISLAND"], stored.passes)
        else:
            taken = greedy_assignment(scenarios, allowed, stored.passes)
        first = True
        for mode, covered in taken:
            base_mode = result["base_modes"][WITHOUT_GRID if state in config["scenario"]["island_availability"] else WITH_GRID]
            reason = "基准方式" if mode == base_mode else ""
            if not reason and base_mode is None:
                reason = "该外网状态没有基准方式"
            elif not reason:
                why = Counter(stored.binding.get((s, base_mode), "PCC 不可用" if (s, base_mode) not in stored.passes else "") for s in covered)
                why.pop("", None)
                reason = "基准方式不通过：" + "、".join(f"{k}×{v}" for k, v in why.most_common()) if why else "基准方式也通过，覆盖断面较少"
            table.append({"availability": state, "event": event, "order": "首选" if first else "其余断面", "mode": mode, "pcc": by_id[mode]["pcc"],
                          **by_id[mode]["switches"], "sections": len(covered), "of_sections": len(scenarios),
                          "section_ids": "全部" if len(covered) == len(scenarios) else ";".join(sorted(section[s] for s in covered)), "reason": reason})
            first = False
        left = sorted(section[s] for s in scenarios if not any(s in c for _, c in taken))
        if left:
            table.append({"availability": state, "event": event, "order": "无方式可覆盖", "mode": "", "pcc": "", "sections": len(left), "of_sections": len(scenarios),
                          "section_ids": ";".join(left), "reason": "结构固有缺陷或未再调度，见 uncovered.csv"})
    return table


def switching(result: Mapping[str, Any], config: Mapping[str, Any]) -> list[dict[str, Any]]:
    """From the base mode to every other mode of the cover: what opens, then what closes."""
    modes = {m["mode"]: m for m in result["modes"]}
    out = []
    for base in dict.fromkeys(b for b in result["base_modes"].values() if b is not None):
        start = modes[base]["switches"]
        for name, m in modes.items():
            if name == base:
                continue
            opens = sorted(s for s, v in m["switches"].items() if start[s] and not v)
            closes = sorted(s for s, v in m["switches"].items() if not start[s] and v)
            out.append({"from": base, "to": name, "sequence": " → ".join([f"分 {s}" for s in opens] + [f"合 {s}" for s in closes]), "switches": len(opens) + len(closes), "transient_check": "待校核"})
    return out


def motor_start(topology: str, cases_root: str | Path, sections_root: str | Path, config: Mapping[str, Any], kernel: Kernel | None = None) -> Matrix[Scenario, Mode]:
    """The motor-start matrix: state before the start x matching grid availability, no event (framework 4.4)."""
    base = Path(cases_root) / TOPOLOGY_DIR / topology
    network = NetworkModel(read_network(base / "network.json", config), config)
    modes = read_modes(base / "modes.csv", network.pcc_switches, legal_only=config["scenario"]["mode_columns"] == "legal_before_contingency")
    events = [e for e in read_events(base / "n1.csv") if e.id in config["motor_start"]["events"]]
    availability = read_availability(base.parent / "grid_availability.json")
    starts = read_start_sections(Path(sections_root) / START_SECTIONS_FILE)
    rows = [Scenario(section, a, e) for section, _ in starts for a in availability if dispatch_matches(section, a, config) for e in events]
    judge = motor.make_judge(network, kernel or Kernel.from_cases(cases_root), config, {section.id: name for section, name in starts})
    return Matrix(rows, modes, judge, applies=lambda scenario, mode: mode.pcc in availability[scenario.availability], key=lambda item: item.id)


def motor_summary(matrix: Matrix[Scenario, Mode], cover_modes: Sequence[str]) -> dict[str, Any]:
    review = lambda c: any(v.criterion == "converter_current" and v.evaluated and not v.passed for v in c.verdicts)  # noqa: E731
    rows = []
    for s in matrix.rows:
        cells = {m.id: matrix.cell(s, m) for m in matrix.columns if matrix.cell(s, m) is not None}
        allowed = {k: c for k, c in cells.items() if "interlock" not in c.failed}
        rows.append({
            "scenario": s.id, "modes_allowed": len(allowed), "modes_passed": sum(c.passed for c in allowed.values()),
            "modes_needing_transient_review": sum(review(c) for c in allowed.values()),
            "cover_modes_passed": ";".join(m for m in cover_modes if m in cells and cells[m].passed),
            "lowest_voltage_pu_in_cover_modes": min((cells[m].record["vm_during_pu"] for m in cover_modes if m in cells and cells[m].record["vm_during_pu"] is not None), default=None),
        })
    return {"scenarios": len(rows), "scenarios_with_a_passing_cover_mode": sum(bool(r["cover_modes_passed"]) for r in rows), "rows": rows}


def write_motor(matrix: Matrix[Scenario, Mode], path: str | Path) -> None:
    with open(path, "w", encoding="utf-8", newline="") as stream:
        out = csv.writer(stream, lineterminator="\n")
        out.writerow(["scenario", "mode", "pcc", "motor", "passed", "binding", "margin", "vm_before_pu", "vm_during_pu", "taps", "capacitors_in", "detail"])
        for s in matrix.rows:
            for m in matrix.columns:
                cell = matrix.cell(s, m)
                if cell is None:
                    continue
                detail = "; ".join(f"{v.criterion}: {v.detail}" for v in cell.verdicts if v.evaluated and v.detail)
                fmt = lambda x: "" if x is None else f"{x:.6f}"  # noqa: E731
                out.writerow([s.id, m.id, m.pcc, cell.record["motor"], int(cell.passed), cell.binding or "", fmt(cell.margin),
                              fmt(cell.record["vm_before_pu"]), fmt(cell.record["vm_during_pu"]), cell.record["taps"], cell.record["capacitors_in"], detail])


def _write_rows(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    keys: list[str] = []
    for row in rows:
        keys += [k for k in row if k not in keys]
    with open(path, "w", encoding="utf-8", newline="") as stream:
        out = csv.DictWriter(stream, fieldnames=keys, lineterminator="\n")
        out.writeheader()
        for row in rows:
            out.writerow({k: (f"{v:.6f}" if isinstance(v, float) else v) for k, v in row.items()})


def run(
    e3_directory: str | Path, cases_root: str | Path, sections_root: str | Path, out: str | Path | None, *,
    config: Mapping[str, Any] | None = None, topologies: Sequence[str] = TOPOLOGIES, with_motor_start: bool = True,
) -> dict[str, Any]:
    """The cover of every topology, their order, and the criteria table of the best one."""
    config = config_module.load() if config is None else config
    weights = read_weights(Path(sections_root) / WEIGHTS_FILE)
    stored = {t: Stored(Path(e3_directory) / t / "matrix.csv", cell_filter(t, cases_root, config)) for t in topologies}
    dispatch = {s.id: s.dispatch_mw for s in read_sections(Path(sections_root) / SECTIONS_FILE)}
    with_grid = {t: keep_grid_connected(t, stored[t], cases_root, config) for t in topologies}
    results = {t: {**analyse(t, stored[t], cases_root, weights, config, dispatch), "with_grid": with_grid[t]} for t in topologies}
    ranking = rank(results)
    best = ranking[0]["topology"]
    table = criteria_table(best, stored[best], results[best], cases_root, config)
    sequences = switching(results[best], config)
    motors = {}
    if with_motor_start:
        kernel = Kernel.from_cases(cases_root)
        for t in topologies:
            matrix = motor_start(t, cases_root, sections_root, config, kernel).evaluate()
            motors[t] = (matrix, motor_summary(matrix, [m["mode"] for m in results[t]["modes"]]))
    summary = {
        "study": "E4 minimum mode cover, ranking, criteria table, motor starting",
        "ranking": ranking,
        # the order of the six levels before 2026-12-09, for the record: the same results without the share of the load supplied without a break
        "ranking_without_uninterrupted_load": rank({t: {**r, "uninterrupted_load": None} for t, r in results.items()}),
        "best_topology": best,
        "topologies": {t: {**{k: v for k, v in results[t].items() if k != "uncovered"}, "uncovered_scenarios": len(results[t]["uncovered"]),
                           **({"motor_start": motors[t][1]} if t in motors else {})} for t in topologies},
        **provenance.manifest(
            inputs={
                "e3": {"files": provenance.hash_files(e3_directory, [Path(e3_directory) / t / "matrix.csv" for t in topologies])},
                "cases": {"commit": provenance.git_commit(cases_root)},
                "sections": {"commit": provenance.git_commit(sections_root), "files": provenance.hash_files(sections_root, [Path(sections_root) / WEIGHTS_FILE, Path(sections_root) / START_SECTIONS_FILE])},
            },
            config_snapshot=config_module.snapshot(dict(config)),
        ),
    }
    if out is not None:
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        _write_rows(out / "ranking.csv", ranking)
        _write_rows(out / "criteria_table.csv", table)
        _write_rows(out / "switching.csv", sequences)
        for t in topologies:
            (out / t).mkdir(exist_ok=True)
            _write_rows(out / t / "uncovered.csv", results[t]["uncovered"])
            # the table and the sequences of every topology, not of the first one alone: places can be shared
            _write_rows(out / t / "criteria_table.csv", criteria_table(t, stored[t], results[t], cases_root, config))
            _write_rows(out / t / "switching.csv", switching(results[t], config))
            _write_rows(out / t / "cover.csv", [{**{k: v for k, v in m.items() if k != "switches"}, **m["switches"]} for m in results[t]["modes"]])
            if t in motors:
                write_motor(motors[t][0], out / t / "motor_start.csv")
    return summary
