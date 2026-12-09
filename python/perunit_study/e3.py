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
from .inputs import SECTIONS_FILE, TOPOLOGIES, TOPOLOGY_DIR, Mode, Scenario, read_events, read_json, read_network, read_modes, read_sections
from .kernel import Kernel
from .matrix import Cell, Matrix
from .model import NetworkModel


def _chunk(args: tuple) -> tuple[dict, dict]:
    topology, cases_root, sections_root, config, section_ids, found, reuse, scope, with_baseline = args
    kernel = Kernel.from_cases(cases_root)
    controlled = e2.build_matrix(topology, cases_root, sections_root, config, sections=section_ids, kernel=kernel, judged=criteria.E3_CRITERIA, short_circuit=found, reuse=reuse, scope=scope).evaluate()
    if not with_baseline:
        return controlled.cells, {}
    baseline = e2.build_matrix(topology, cases_root, sections_root, config_module.without_controls(dict(config)), sections=section_ids, kernel=kernel, reuse=reuse, scope=scope).evaluate()
    return controlled.cells, baseline.cells


def short_circuit_scan(topology: str, cases_root: str | Path, config: Mapping[str, Any], kernel: Kernel | None = None):
    """The Ik max scan of one topology: its matrix (events x modes) and the raw results."""
    base = Path(cases_root) / TOPOLOGY_DIR / topology
    network = NetworkModel(read_network(base / "network.json", config), config)
    modes = read_modes(base / "modes.csv", network.pcc_switches, legal_only=config["scenario"]["mode_columns"] == "legal_before_contingency")
    events = read_events(base / "n1.csv")
    found = sc.scan(network, modes, events, config=config, kernel=kernel or Kernel.from_cases(cases_root))
    return sc.as_matrix(network, modes, events, found, config).evaluate(), found


def evaluate(
    topology: str, cases_root: str | Path, sections_root: str | Path, config: Mapping[str, Any], *,
    sections: Sequence[str] | None = None, processes: int = 1, chunk: int = 3, reuse: bool = False, scope: str = "all", with_baseline: bool = True,
) -> tuple[Matrix[Scenario, Mode], Matrix[Scenario, Mode]]:
    """The controlled matrix and the baseline of one topology, evaluated section by section in parallel.

    ``reuse`` and ``scope`` are those of :func:`e2.build_matrix`. The E3
    stage itself solves every cell (both at their defaults); the stages
    that solve the matrix again for a comparison (E5, E6) use them.
    Without ``with_baseline`` the matrix without controls is left empty.
    """
    ids = [s.id for s in read_sections(Path(sections_root) / SECTIONS_FILE)] if sections is None else list(sections)
    parts = [ids[i:i + chunk] for i in range(0, len(ids), chunk)]
    found = short_circuit_scan(topology, cases_root, config)[1]  # the same for every section: scanned once
    jobs = [(topology, str(cases_root), str(sections_root), dict(config), part, found, reuse, scope, with_baseline) for part in parts]
    if processes > 1 and len(jobs) > 1:
        with ProcessPoolExecutor(max_workers=processes) as pool:
            results = list(pool.map(_chunk, jobs))
    else:
        results = list(map(_chunk, jobs))
    controlled = e2.build_matrix(topology, cases_root, sections_root, config, sections=sections, judged=criteria.E3_CRITERIA, scope=scope)
    baseline = e2.build_matrix(topology, cases_root, sections_root, config_module.without_controls(dict(config)), sections=sections, scope=scope)
    for cells, base_cells in results:
        controlled.cells.update(cells)
        baseline.cells.update(base_cells)
    return controlled, baseline


ADDED = criteria.ADDED_BY_E3  # the criteria the baseline lacks: short circuit, peak current, capacitor step, PCC power factor


def passes_without(cell: Cell, left_out: Sequence[str] = ADDED) -> bool:
    """Whether a cell passes if some criteria are left out; by default those the baseline lacks."""
    return all(v.passed for v in cell.verdicts if v.evaluated and v.criterion not in left_out)


def compare(controlled: Matrix[Scenario, Mode], baseline: Matrix[Scenario, Mode]) -> dict[str, Any]:
    """Every cell before and after the controls; the criteria the baseline lacks (:data:`ADDED`) counted apart."""
    moves: Counter[str] = Counter()
    gained: Counter[str] = Counter()
    lost: Counter[str] = Counter()
    for key, after in controlled.cells.items():
        before = baseline.cells[key]
        ok_after = passes_without(after)
        moves[f"{'pass' if before.passed else 'fail'}_to_{'pass' if ok_after else 'fail'}"] += 1
        if not before.passed and ok_after:
            gained[before.binding or ""] += 1
        if before.passed and not ok_after:
            lost[next(v.criterion for v in after.verdicts if v.evaluated and not v.passed and v.criterion not in ADDED)] += 1
    covered = lambda m, ok: sum(any((c := m.cell(r, col)) is not None and ok(c) for col in m.columns) for r in m.rows)  # noqa: E731
    return {
        "cells": dict(sorted(moves.items())),
        "fail_to_pass_by_baseline_binding_criterion": dict(sorted(gained.items())),
        "pass_to_fail_by_criterion": dict(sorted(lost.items())),
        "scenarios_covered_baseline": covered(baseline, lambda c: c.passed),
        "scenarios_covered_with_controls_without_added_criteria": covered(controlled, lambda c: passes_without(c)),
        "scenarios_covered_with_controls": covered(controlled, lambda c: c.passed),
        "cells_failing_added_criteria_only": sum(not c.passed and passes_without(c) for c in controlled.cells.values()),
        **{f"cells_failing_{name}": sum(name in c.failed for c in controlled.cells.values()) for name in ADDED},
        **{f"cells_failing_{name}_only": sum(c.failed == (name,) for c in controlled.cells.values()) for name in ADDED},
        **{f"scenarios_covered_without_{name}": covered(controlled, lambda c, name=name: passes_without(c, (name,))) for name in ADDED},
    }


def control_statistics(controlled: Matrix[Scenario, Mode]) -> dict[str, Any]:
    solved = [c for c in controlled.cells.values() if c.record["control_rounds"]]
    return {
        "cells_with_control": len(solved),
        "cells_not_at_rest": sum(not c.record["control_at_rest"] for c in solved),
        "cells_with_capacitors_in": sum(bool(c.record["capacitors_in"]) for c in solved),
        "cells_with_taps_moved": sum(bool(c.record["taps"]) for c in solved),
        "solves": sum(c.record["control_solves"] for c in controlled.cells.values()),
        "cells_with_bess_regulation": sum(bool(c.record["bess_regulation"]) for c in solved),
        "cells_with_a_bess_at_its_reactive_limit": sum("at limit" in c.record["bess_regulation"] for c in solved),
        "cells_with_a_bus_not_held": sum("not held" in c.record["bess_regulation"] for c in solved),
        "cells_with_grid_bess_reactive_power": sum(bool(c.record["grid_bess_q_mvar"]) for c in solved),
        "largest_grid_bess_reactive_power_mvar": max((c.record["grid_bess_q_mvar"] for c in solved if c.record["grid_bess_q_mvar"]), default=None),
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
        "failing_peak_current": sum("peak_current" in c.failed for c in cells),
        "with_converter_fed_buses": sum(c.record["converter_fed_buses"] > 0 for c in cells),
        "highest_converter_bound_ka": max((c.record["converter_bound_ka"] for c in cells if c.record["converter_bound_ka"] is not None), default=None),
        **{f"highest_{k}": max((c.record[k] for c in cells if c.record[k] is not None), default=None) for k in levels},
    }


def min_scan(topology: str, cases_root: str | Path, config: Mapping[str, Any], kernel: Kernel | None = None) -> list[dict[str, Any]]:
    """The scan of the lowest currents of one topology (:func:`perunit_study.sc.min_rows`). Recorded, not judged."""
    base = Path(cases_root) / TOPOLOGY_DIR / topology
    network = NetworkModel(read_network(base / "network.json", config), config)
    modes = read_modes(base / "modes.csv", network.pcc_switches, legal_only=config["scenario"]["mode_columns"] == "legal_before_contingency")
    events = read_events(base / "n1.csv")
    found = sc.scan_min(network, modes, events, config=config, kernel=kernel or Kernel.from_cases(cases_root))
    return sc.min_rows(network, modes, events, found, config)


def min_scan_statistics(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The lowest of the lowest currents and of the short-circuit ratio, grid connected and off grid, over the allowed pairs."""
    def part(here: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {"cases": len(here)}
        for key in (k for k in (here[0] if here else {}) if k.startswith(("ik_min_sources_", "scr_min"))):
            values = [(r[key], r) for r in here if r[key] is not None]
            low = min(values, key=lambda t: t[0], default=None)
            out[f"lowest_{key}"] = None if low is None else low[0]
            out[f"lowest_{key}_at"] = "" if low is None else f"{low[1]['mode']} {low[1]['event']}"
        for key in (k for k in (here[0] if here else {}) if k.startswith("capacitive_current_")):
            values = [r[key] for r in here if isinstance(r[key], float)]
            out[f"highest_{key}"] = max(values) if values else ("no data" if any(r[key] == "no data" for r in here) else None)
        out["cases_without_voltage_source"] = sum(all(r[k] is None for k in r if k.startswith("ik_min_sources_")) for r in here)
        return out

    allowed = [r for r in rows if r["allowed"]]
    return {"grid_connected": part([r for r in allowed if r["pcc"] != "ISLAND"]), "island": part([r for r in allowed if r["pcc"] == "ISLAND"]), "record_only": True}


TAP_RANGE_FILE = "tap_range.json"


def tap_range(controlled: Matrix[Scenario, Mode], config: Mapping[str, Any]) -> dict[str, Any]:
    """How far the tap control went in a matrix, for the question whether another range would change a cell.

    The tap control reads the range in two places: a step beyond it is
    refused, and the passes of one run are bounded by it. A run is the same
    with a narrower range if no position beyond that range was tried and
    the passes it took fit the bound of that range; it is the same with a
    wider range if no step was refused and the passes did not run out.
    """
    cells = list(controlled.cells.values())
    return {
        "steps_each_side": int(config["tap_control"]["steps_each_side"]),
        "transformers": len(config["tap_control"]["transformers"]),
        "cells": len(cells),
        "tap_abs_max": max((c.record.get("tap_abs_max", 0) for c in cells), default=0),
        "tap_rounds_max": max((c.record.get("tap_rounds_max", 0) for c in cells), default=0),
        "cells_blocked": sum(bool(c.record.get("tap_blocked", 0)) for c in cells),
    }


def same_with_tap_range(found: Mapping[str, Any], steps_each_side: int) -> bool:
    """Whether the matrix ``found`` is of (:func:`tap_range`) is the same with another range of the tap changers."""
    if steps_each_side < found["steps_each_side"]:
        return found["tap_abs_max"] <= steps_each_side and found["tap_rounds_max"] <= 2 * steps_each_side * found["transformers"] + 1
    return steps_each_side == found["steps_each_side"] or found["cells_blocked"] == 0


PF_BINS_MW = (1.0, 5.0, 10.0, 20.0)  # edges of the classes of |P| exchanged with the grid


def pcc_power_factor_statistics(controlled: Matrix[Scenario, Mode], config: Mapping[str, Any]) -> dict[str, Any]:
    """Grid-connected cells below the power-factor target at the PCC, by the active power exchanged.

    A cell counts if it has a solution with a grid in service. The
    criterion (``pcc_power_factor``) judges the reactive power drawn with a
    tolerance and leaves reactive power sent back alone, so it fails fewer
    cells than are below the target here.
    """
    target = float(config["pcc_power_factor_min"]["value"])
    labels = [f"<{PF_BINS_MW[0]:g}"] + [f"{a:g}-{b:g}" for a, b in zip(PF_BINS_MW, PF_BINS_MW[1:])] + [f">={PF_BINS_MW[-1]:g}"]

    def label(p: float) -> str:
        return labels[sum(abs(p) >= edge for edge in PF_BINS_MW)]

    cells = [c for c in controlled.cells.values() if c.record.get("pcc_power_factor") is not None]
    below = [c for c in cells if c.record["pcc_power_factor"] < target]
    passing = [c for c in below if c.passed]

    def spread(here: Sequence[Cell]) -> dict[str, int]:
        count = Counter(label(c.record["grid_p_mw"]) for c in here)
        return {name: count.get(name, 0) for name in labels}

    return {
        "target": target, "cells_grid_connected_with_solution": len(cells), "cells_below_target": len(below),
        "cells_below_target_that_pass": len(passing),
        "below_target_by_abs_p_mw": spread(below), "below_target_that_pass_by_abs_p_mw": spread(passing),
        "below_target_drawing_q": sum(c.record["grid_q_mvar"] > 0.0 for c in below),
        "below_target_returning_q": sum(c.record["grid_q_mvar"] < 0.0 for c in below),
        "below_target_exporting_p": sum(c.record["grid_p_mw"] < 0.0 for c in below),
        "lowest_power_factor": min((c.record["pcc_power_factor"] for c in below), default=None),
        "judged": bool(config["pcc_power_factor_min"]["judged"]),
        "cells_failing_the_criterion": sum("pcc_power_factor" in c.failed for c in cells),
        "largest_shortfall_mvar": max((c.record["grid_q_mvar"] - c.record["pcc_q_allowed_mvar"] for c in cells if "pcc_power_factor" in c.failed), default=None),
    }


def write_comparison(controlled: Matrix[Scenario, Mode], baseline: Matrix[Scenario, Mode], path: str | Path) -> None:
    """One row per cell whose verdict the controls change (the criteria the baseline lacks left out)."""
    with open(path, "w", encoding="utf-8", newline="") as stream:
        out = csv.writer(stream, lineterminator="\n")
        out.writerow(["scenario", "mode", "before", "after", "vm_min_before_pu", "vm_min_after_pu", "vm_max_before_pu", "vm_max_after_pu", "capacitors_in", "taps"])
        for s in controlled.rows:
            for m in controlled.columns:
                after, before = controlled.cell(s, m), baseline.cell(s, m)
                if after is None or before.passed == passes_without(after):
                    continue
                failed_after = next((v.criterion for v in after.verdicts if v.evaluated and not v.passed and v.criterion not in ADDED), "")
                out.writerow([s.id, m.id, "P" if before.passed else f"F:{before.binding}", f"F:{failed_after}" if failed_after else "P",
                              *[e2._fmt(x) for x in (before.record["vm_min_pu"], after.record["vm_min_pu"], before.record["vm_max_pu"], after.record["vm_max_pu"])],
                              after.record["capacitors_in"], after.record["taps"]])


def run(
    cases_root: str | Path, sections_root: str | Path, out: str | Path | None, *, config: Mapping[str, Any] | None = None,
    topologies: Sequence[str] = TOPOLOGIES, sections: Sequence[str] | None = None, processes: int = 1, full: bool = False,
) -> dict[str, Any]:
    """Evaluate, write under ``out`` and return the summary.

    A case that several scenarios share (an off-grid mode in the four grid
    states) is solved once; ``full`` solves every cell on its own, for a
    check: the files are byte for byte the same.
    """
    config = config_module.load() if config is None else config
    if not config["controls"]["enabled"]:
        raise config_module.ConfigError("E3 is the run with controls: controls.enabled is false")
    results: dict[str, Any] = {}
    for topology in topologies:
        controlled, baseline = evaluate(topology, cases_root, sections_root, config, sections=sections, processes=processes, reuse=not full)
        scan_matrix, _ = short_circuit_scan(topology, cases_root, config)
        low = min_scan(topology, cases_root, config)
        steps = capacitor_steps(controlled)
        results[topology] = {
            **e2.summarise(controlled, config),
            "baseline_without_controls": {k: v for k, v in e2.summarise(baseline, config_module.without_controls(dict(config))).items() if k in ("cells_passed", "scenarios_covered", "failed_cells_by_binding_criterion", "coverage_by_class")},
            "control_effect": compare(controlled, baseline),
            "control": control_statistics(controlled),
            "short_circuit_scan": short_circuit_statistics(scan_matrix),
            "min_short_circuit_scan": min_scan_statistics(low),
            "pcc_power_factor": pcc_power_factor_statistics(controlled, config),
            "capacitor_step": capacitor_step_statistics(steps),
        }
        if out is not None:
            directory = Path(out) / topology
            e2.write(controlled, directory, config)
            (directory / TAP_RANGE_FILE).write_text(json.dumps(tap_range(controlled, config), indent=1, sort_keys=True) + "\n", encoding="utf-8")
            sc.write(scan_matrix, directory / "ik_max.csv")
            sc.write_min(low, directory / "ik_min.csv")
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
