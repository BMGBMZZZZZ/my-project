"""E3: the survival matrices with the controls, and the Ik max scan (framework 9.4).

The matrix of E2 is solved again with the control loops of framework 6:
storage converters that hold their voltage off grid, capacitor switching,
on-load tap changing. The short-circuit criterion joins the others, from a
scan of mode x event. The same run evaluates the baseline without controls,
so that every cell can be compared before and after.
"""

from __future__ import annotations

import csv
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import config as config_module
from . import criteria, e2, provenance, sc
from .inputs import SECTIONS_FILE, TOPOLOGIES, TOPOLOGY_DIR, Mode, Scenario, read_events, read_json, read_modes, read_sections
from .kernel import Kernel
from .matrix import Cell, Matrix
from .model import NetworkModel


def _chunk(args: tuple) -> tuple[dict, dict]:
    topology, cases_root, sections_root, config, section_ids = args
    kernel = Kernel.from_cases(cases_root)
    found = short_circuit_scan(topology, cases_root, config, kernel)[1]
    controlled = e2.build_matrix(topology, cases_root, sections_root, config, sections=section_ids, kernel=kernel, judged=criteria.E3_CRITERIA, short_circuit=found).evaluate()
    baseline = e2.build_matrix(topology, cases_root, sections_root, config_module.without_controls(dict(config)), sections=section_ids, kernel=kernel).evaluate()
    return controlled.cells, baseline.cells


def short_circuit_scan(topology: str, cases_root: str | Path, config: Mapping[str, Any], kernel: Kernel | None = None):
    """The Ik max scan of one topology: its matrix (events x modes) and the raw results."""
    base = Path(cases_root) / TOPOLOGY_DIR / topology
    network = NetworkModel(read_json(base / "network.json"), config)
    modes = read_modes(base / "modes.csv", network.pcc_switches, legal_only=config["scenario"]["mode_columns"] == "legal_before_contingency")
    events = read_events(base / "n1.csv")
    found = sc.scan(network, modes, events, config=config, kernel=kernel or Kernel.from_cases(cases_root))
    return sc.as_matrix(network, modes, events, found, config).evaluate(), found


def evaluate(
    topology: str, cases_root: str | Path, sections_root: str | Path, config: Mapping[str, Any], *,
    sections: Sequence[str] | None = None, processes: int = 1, chunk: int = 3,
) -> tuple[Matrix[Scenario, Mode], Matrix[Scenario, Mode]]:
    """The controlled matrix and the baseline of one topology, evaluated section by section in parallel."""
    ids = [s.id for s in read_sections(Path(sections_root) / SECTIONS_FILE)] if sections is None else list(sections)
    parts = [ids[i:i + chunk] for i in range(0, len(ids), chunk)]
    jobs = [(topology, str(cases_root), str(sections_root), dict(config), part) for part in parts]
    if processes > 1 and len(jobs) > 1:
        with ProcessPoolExecutor(max_workers=processes) as pool:
            results = list(pool.map(_chunk, jobs))
    else:
        results = list(map(_chunk, jobs))
    controlled = e2.build_matrix(topology, cases_root, sections_root, config, sections=sections, judged=criteria.E3_CRITERIA)
    baseline = e2.build_matrix(topology, cases_root, sections_root, config_module.without_controls(dict(config)), sections=sections)
    for cells, base_cells in results:
        controlled.cells.update(cells)
        baseline.cells.update(base_cells)
    return controlled, baseline


def passes_without(cell: Cell, criterion: str) -> bool:
    """Whether a cell passes if one criterion is left out."""
    return all(v.passed for v in cell.verdicts if v.evaluated and v.criterion != criterion)


def compare(controlled: Matrix[Scenario, Mode], baseline: Matrix[Scenario, Mode]) -> dict[str, Any]:
    """Every cell before and after the controls; the short-circuit criterion, which the baseline lacks, counted apart."""
    moves: Counter[str] = Counter()
    gained: Counter[str] = Counter()
    lost: Counter[str] = Counter()
    for key, after in controlled.cells.items():
        before = baseline.cells[key]
        ok_after = passes_without(after, "short_circuit")
        moves[f"{'pass' if before.passed else 'fail'}_to_{'pass' if ok_after else 'fail'}"] += 1
        if not before.passed and ok_after:
            gained[before.binding or ""] += 1
        if before.passed and not ok_after:
            lost[next(v.criterion for v in after.verdicts if v.evaluated and not v.passed and v.criterion != "short_circuit")] += 1
    covered = lambda m, ok: sum(any((c := m.cell(r, col)) is not None and ok(c) for col in m.columns) for r in m.rows)  # noqa: E731
    return {
        "cells": dict(sorted(moves.items())),
        "fail_to_pass_by_baseline_binding_criterion": dict(sorted(gained.items())),
        "pass_to_fail_by_criterion": dict(sorted(lost.items())),
        "scenarios_covered_baseline": covered(baseline, lambda c: c.passed),
        "scenarios_covered_with_controls_without_short_circuit": covered(controlled, lambda c: passes_without(c, "short_circuit")),
        "scenarios_covered_with_controls": covered(controlled, lambda c: c.passed),
        "cells_failing_short_circuit_only": sum(not c.passed and passes_without(c, "short_circuit") for c in controlled.cells.values()),
    }


def control_statistics(controlled: Matrix[Scenario, Mode]) -> dict[str, Any]:
    solved = [c for c in controlled.cells.values() if c.record["control_rounds"]]
    return {
        "cells_with_control": len(solved),
        "cells_not_at_rest": sum(not c.record["control_at_rest"] for c in solved),
        "cells_with_capacitors_in": sum(bool(c.record["capacitors_in"]) for c in solved),
        "cells_with_taps_moved": sum(bool(c.record["taps"]) for c in solved),
        "power_flows": sum(c.record["control_solves"] for c in controlled.cells.values()),
        "notes": dict(sorted(Counter(n for c in solved for n in set(filter(None, c.record["control_notes"].split(";")))).items())),
    }


def capacitor_steps(controlled: Matrix[Scenario, Mode]) -> list[dict[str, Any]]:
    """Every recorded capacitor step of every cell (framework 5.2): the change at the group's own bus and the largest anywhere."""
    out = []
    for s in controlled.rows:
        for m in controlled.columns:
            cell = controlled.cell(s, m)
            if cell is None or not cell.record.get("cap_steps"):
                continue
            for text in cell.record["cap_steps"].split(";"):
                capacitor, direction, *rest = text.split(":")
                if rest == ["no solution"]:
                    out.append({"scenario": s.id, "mode": m.id, "pcc": m.pcc, "capacitor": capacitor, "direction": direction, "own": None, "any": None, "bus": ""})
                    continue
                own, largest = rest
                value, _, bus = largest.partition("@")
                out.append({"scenario": s.id, "mode": m.id, "pcc": m.pcc, "capacitor": capacitor, "direction": direction,
                            "own": float(own) if own else None, "any": float(value) if value else None, "bus": bus})
    return out


def capacitor_step_statistics(steps: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The largest voltage change of one capacitor step, grid connected and off grid. Recorded, not judged."""
    def part(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        solved = [r for r in rows if r["any"] is not None]
        own = [r for r in solved if r["own"] is not None]
        worst = max(solved, key=lambda r: abs(r["any"]), default=None)
        worst_own = max(own, key=lambda r: abs(r["own"]), default=None)
        ranked = sorted(abs(r["own"]) for r in own)
        return {
            "steps": len(rows), "without_solution": len(rows) - len(solved),
            "largest_change_pu": None if worst is None else worst["any"],
            "largest_change_at": "" if worst is None else f"{worst['scenario']} {worst['mode']} {worst['capacitor']}:{worst['direction']}@{worst['bus']}",
            "largest_change_at_own_bus_pu": None if worst_own is None else worst_own["own"],
            "largest_change_at_own_bus_at": "" if worst_own is None else f"{worst_own['scenario']} {worst_own['mode']} {worst_own['capacitor']}:{worst_own['direction']}",
            "median_abs_change_at_own_bus_pu": ranked[len(ranked) // 2] if ranked else None,
        }

    return {"grid_connected": part([r for r in steps if r["pcc"] != "ISLAND"]), "island": part([r for r in steps if r["pcc"] == "ISLAND"]),
            "power_flows": len(steps)}


def write_capacitor_steps(steps: Sequence[Mapping[str, Any]], path: str | Path) -> None:
    """One row per mode, capacitor group and direction: how many cells, and the largest changes with where they occur."""
    groups: dict[tuple[str, str, str, str], list[Mapping[str, Any]]] = {}
    for r in steps:
        groups.setdefault((r["mode"], r["pcc"], r["capacitor"], r["direction"]), []).append(r)
    with open(path, "w", encoding="utf-8", newline="") as stream:
        out = csv.writer(stream, lineterminator="\n")
        out.writerow(["mode", "pcc", "capacitor", "direction", "cells", "without_solution", "dv_own_bus_max_pu", "dv_own_bus_max_scenario",
                      "dv_own_bus_median_abs_pu", "dv_max_pu", "dv_max_bus", "dv_max_scenario"])
        for (mode, pcc, capacitor, direction), rows in groups.items():
            solved = [r for r in rows if r["any"] is not None]
            own = [r for r in solved if r["own"] is not None]
            a = max(own, key=lambda r: abs(r["own"]), default=None)
            b = max(solved, key=lambda r: abs(r["any"]), default=None)
            ranked = sorted(abs(r["own"]) for r in own)
            out.writerow([mode, pcc, capacitor, direction, len(rows), len(rows) - len(solved),
                          "" if a is None else f"{a['own']:+.6f}", "" if a is None else a["scenario"], f"{ranked[len(ranked) // 2]:.6f}" if ranked else "",
                          "" if b is None else f"{b['any']:+.6f}", "" if b is None else b["bus"], "" if b is None else b["scenario"]])


def short_circuit_statistics(matrix: Matrix) -> dict[str, Any]:
    cells = list(matrix.cells.values())
    levels = sorted(k for k in (cells[0].record if cells else {}) if k.startswith("ik_max_"))
    return {
        "cases": len(cells),
        "not_allowed": sum("interlock" in c.failed for c in cells),
        "failing": sum("short_circuit" in c.failed for c in cells),
        "with_buses_not_evaluated": sum(c.record["not_evaluated_buses"] > 0 for c in cells),
        **{f"highest_{k}": max((c.record[k] for c in cells if c.record[k] is not None), default=None) for k in levels},
    }


def write_comparison(controlled: Matrix[Scenario, Mode], baseline: Matrix[Scenario, Mode], path: str | Path) -> None:
    """One row per cell whose verdict the controls change (short-circuit criterion left out)."""
    with open(path, "w", encoding="utf-8", newline="") as stream:
        out = csv.writer(stream, lineterminator="\n")
        out.writerow(["scenario", "mode", "before", "after", "vm_min_before_pu", "vm_min_after_pu", "vm_max_before_pu", "vm_max_after_pu", "capacitors_in", "taps"])
        for s in controlled.rows:
            for m in controlled.columns:
                after, before = controlled.cell(s, m), baseline.cell(s, m)
                if after is None or before.passed == passes_without(after, "short_circuit"):
                    continue
                failed_after = next((v.criterion for v in after.verdicts if v.evaluated and not v.passed and v.criterion != "short_circuit"), "")
                out.writerow([s.id, m.id, "P" if before.passed else f"F:{before.binding}", f"F:{failed_after}" if failed_after else "P",
                              *[e2._fmt(x) for x in (before.record["vm_min_pu"], after.record["vm_min_pu"], before.record["vm_max_pu"], after.record["vm_max_pu"])],
                              after.record["capacitors_in"], after.record["taps"]])


def run(
    cases_root: str | Path, sections_root: str | Path, out: str | Path | None, *, config: Mapping[str, Any] | None = None,
    topologies: Sequence[str] = TOPOLOGIES, sections: Sequence[str] | None = None, processes: int = 1,
) -> dict[str, Any]:
    """Evaluate, write under ``out`` and return the summary."""
    config = config_module.load() if config is None else config
    if not config["controls"]["enabled"]:
        raise config_module.ConfigError("E3 is the run with controls: controls.enabled is false")
    results: dict[str, Any] = {}
    for topology in topologies:
        controlled, baseline = evaluate(topology, cases_root, sections_root, config, sections=sections, processes=processes)
        scan_matrix, _ = short_circuit_scan(topology, cases_root, config)
        steps = capacitor_steps(controlled)
        results[topology] = {
            **e2.summarise(controlled, config),
            "baseline_without_controls": {k: v for k, v in e2.summarise(baseline, config_module.without_controls(dict(config))).items() if k in ("cells_passed", "scenarios_covered", "failed_cells_by_binding_criterion", "coverage_by_class")},
            "control_effect": compare(controlled, baseline),
            "control": control_statistics(controlled),
            "short_circuit_scan": short_circuit_statistics(scan_matrix),
            "capacitor_step": capacitor_step_statistics(steps),
        }
        if out is not None:
            directory = Path(out) / topology
            e2.write(controlled, directory, config)
            sc.write(scan_matrix, directory / "ik_max.csv")
            write_comparison(controlled, baseline, directory / "control_effect.csv")
            write_capacitor_steps(steps, directory / "capacitor_step.csv")
    case_files, section_files = e2.input_files(cases_root, sections_root, topologies)
    summary = {
        "study": "E3 survival matrix with controls, Ik max scan",
        "topologies": results,
        "sections": "all" if sections is None else sorted(sections),
        **provenance.manifest(
            inputs={
                "cases": {"commit": provenance.git_commit(cases_root), "files": provenance.hash_files(cases_root, case_files)},
                "sections": {"commit": provenance.git_commit(sections_root), "files": provenance.hash_files(sections_root, section_files)},
            },
            config_snapshot=config_module.snapshot(dict(config)),
        ),
    }
    if out is not None:
        Path(out).mkdir(parents=True, exist_ok=True)
        (Path(out) / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return summary
