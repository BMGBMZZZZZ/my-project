"""E6: the droop power flow off grid and the static voltage stability margin (framework 9.4).

Both are recorded, not judged (framework 5.2).

**Droop.** Every cell of an island mode is solved again with
``droop.enabled``: the sources of an island share the active power by their
droops (:mod:`perunit_study.droop`) and the controls act on that state. The
steady-state frequency deviation and the shares are written per island, a
deviation beyond ``droop.flag_abs_df_hz`` is flagged, and the verdict of
each cell is held against the one of the E3 run, which balances every
island with one named source. The matrix of the study stays the one of E3.

**Margin.** For the best topology and the modes of its minimum cover, every
scenario: all loads are raised by one factor at constant power factor, the
sources keep the rules of the case, taps and capacitor steps stay where the
controls left them, and the largest factor with a solution is found by
bisection (``voltage_stability``). The margin is that factor less one.
"""

from __future__ import annotations

import copy
import csv
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import config as config_module
from . import criteria, e2, e3, e4, provenance, sc_factor
from .control import solve_with_controls
from .inputs import SECTIONS_FILE, TOPOLOGIES, TOPOLOGY_DIR, WEIGHTS_FILE, Mode, Scenario, dispatch_matches, read_network, read_sections
from .kernel import Kernel
from .matrix import Matrix
from .model import NetworkModel
from .solve import solve
from .state import State

ISLAND = "ISLAND"
DROOP_KEYS = ("droop_islands", "droop_islands_sharing", "droop_df_hz", "droop_abs_df_max_hz", "droop_abs_df_max_sharing_hz", "droop_p_mw", "droop_p0_mw", "droop_at_limit", "droop_flag", "droop_balance_mw")


def with_droop(config: Mapping[str, Any], percent: float | None = None) -> dict[str, Any]:
    """The same configuration with the droop power flow on, and with another common droop if one is given."""
    body = copy.deepcopy(dict(config))
    body["droop"]["enabled"] = True
    if percent is not None:
        body["droop"]["droop_percent"]["default"] = float(percent)
    return config_module.check(body)


def check_run(e3_directory: str | Path, config: Mapping[str, Any]) -> None:
    """Refuse an E3 run that was made with another configuration, or with the droop power flow on."""
    sc_factor.factor_of_run(e3_directory, config)


# --- droop ------------------------------------------------------------------

def _island_chunk(args: tuple) -> dict:
    topology, cases_root, sections_root, config, section_ids, found = args
    matrix = e2.build_matrix(topology, cases_root, sections_root, config, sections=section_ids, kernel=Kernel.from_cases(cases_root), judged=criteria.E3_CRITERIA, short_circuit=found)
    matrix.columns = [m for m in matrix.columns if m.pcc == ISLAND]
    return matrix.evaluate().cells


def island_matrix(topology: str, cases_root: str | Path, sections_root: str | Path, config: Mapping[str, Any], *, sections: Sequence[str] | None = None, processes: int = 1, chunk: int = 3) -> Matrix[Scenario, Mode]:
    """The cells of the island modes of one topology, solved with the configuration given (the droop power flow, if it is on)."""
    ids = [s.id for s in read_sections(Path(sections_root) / SECTIONS_FILE)] if sections is None else list(sections)
    found = e3.short_circuit_scan(topology, cases_root, config)[1]
    jobs = [(topology, str(cases_root), str(sections_root), dict(config), ids[i:i + chunk], found) for i in range(0, len(ids), chunk)]
    if processes > 1 and len(jobs) > 1:
        with ProcessPoolExecutor(max_workers=processes) as pool:
            results = list(pool.map(_island_chunk, jobs))
    else:
        results = list(map(_island_chunk, jobs))
    matrix = e2.build_matrix(topology, cases_root, sections_root, config, sections=sections, judged=criteria.E3_CRITERIA)
    matrix.columns = [m for m in matrix.columns if m.pcc == ISLAND]
    for cells in results:
        matrix.cells.update(cells)
    return matrix


def stored_cells(e3_directory: str | Path, topology: str) -> dict[tuple[str, str], dict[str, str]]:
    """The island-mode rows of the ``cells.csv`` of an E3 run."""
    with open(Path(e3_directory) / topology / "cells.csv", encoding="utf-8", newline="") as stream:
        return {(row["scenario"], row["mode"]): row for row in csv.DictReader(stream) if row["pcc"] == ISLAND}


def droop_rows(topology: str, matrix: Matrix[Scenario, Mode], stored: Mapping[tuple[str, str], Mapping[str, str]]) -> list[dict[str, Any]]:
    """One row per cell of an island mode that has a state: the droop record, and the verdicts of both ways of balancing."""
    rows = []
    for s in matrix.rows:
        for m in matrix.columns:
            cell = matrix.cell(s, m)
            if cell is None:
                continue
            before = stored[(s.id, m.id)]
            if not cell.record["droop_islands"] and before["power_flow_detail"].startswith("("):
                continue  # no power flow either way: an interlock, or nothing energized
            rows.append({
                "topology": topology, "scenario": s.id, "mode": m.id,
                **{k[6:]: cell.record[k] for k in DROOP_KEYS},
                "passed_balancing_source": int(before["passed"] == "1"), "binding_balancing_source": before["binding"],
                "passed_droop": int(cell.passed), "binding_droop": cell.binding or "",
                "same_state": int(_same_state(cell.record, before)),
            })
    return rows


def _same_state(record: Mapping[str, Any], before: Mapping[str, str]) -> bool:
    """Whether a cell solved with droop shows the state the E3 run stored, to the digits stored."""
    return all(e2._fmt(record.get(k)) == before[k] for k in ("vm_min_pu", "vm_max_pu", "loss_mw", "line_loading_max_percent", "trafo_loading_max_percent", "capacitors_in", "taps"))


def droop_summary(rows: Sequence[Mapping[str, Any]], config: Mapping[str, Any]) -> dict[str, Any]:
    sharing = [r for r in rows if r["islands_sharing"]]
    single = [r for r in rows if r["islands"] and not r["islands_sharing"]]
    with_frequency = [r for r in rows if r["abs_df_max_hz"] is not None]
    worst = max(with_frequency, key=lambda r: r["abs_df_max_hz"], default=None)
    worst_shared = max((r for r in rows if r["abs_df_max_sharing_hz"] is not None), key=lambda r: r["abs_df_max_sharing_hz"], default=None)
    beyond = [r for r in rows if r["abs_df_max_sharing_hz"] is not None and r["abs_df_max_sharing_hz"] > float(config["droop"]["flag_abs_df_hz"])]
    balance = [abs(r["balance_mw"]) for r in rows if r["balance_mw"] is not None]
    different = [r for r in sharing if r["passed_balancing_source"] != r["passed_droop"]]
    return {
        "cells_with_a_state": len(rows),
        "cells_with_islands_sharing": len(sharing),
        "cells_with_single_source_islands_only": len(single),
        "single_source_cells_with_the_state_of_e3": sum(r["same_state"] for r in single),
        "single_source_cells_with_another_verdict": sum(r["passed_balancing_source"] != r["passed_droop"] for r in single),
        "largest_abs_df_hz": None if worst is None else worst["abs_df_max_hz"],
        "largest_abs_df_at": "" if worst is None else f"{worst['topology']} {worst['scenario']} {worst['mode']} ({worst['df_hz']})",
        # the same over the islands in which two or more sources share: an island with one source has the deviation its set-point gives
        "largest_abs_df_hz_where_sources_share": None if worst_shared is None else worst_shared["abs_df_max_sharing_hz"],
        "largest_abs_df_where_sources_share_at": "" if worst_shared is None else f"{worst_shared['topology']} {worst_shared['scenario']} {worst_shared['mode']} ({worst_shared['df_hz']})",
        "cells_beyond_the_band_where_sources_share": len(beyond),
        "flag_abs_df_hz": float(config["droop"]["flag_abs_df_hz"]),
        "cells_flagged": sum(bool(r["flag"]) for r in rows),
        "cells_without_a_frequency_within_the_limits": sum("no frequency" in r["flag"] for r in rows),
        "cells_with_a_source_at_its_limit": sum(bool(r["at_limit"].replace(";", "")) for r in rows),
        "largest_abs_balance_mw": max(balance, default=None),
        "cells_whose_verdict_differs": len(different),
        "pass_with_balancing_source_fail_with_droop": sum(r["passed_balancing_source"] and not r["passed_droop"] for r in different),
        "fail_with_balancing_source_pass_with_droop": sum(r["passed_droop"] and not r["passed_balancing_source"] for r in different),
    }


def scenarios_covered(matrix: Matrix[Scenario, Mode], stored_matrix: e4.Stored, modes: Sequence[str] | None = None) -> tuple[int, int]:
    """Scenarios with a passing mode, with the island modes as E3 has them and as the droop power flow has them."""
    names = [m for m in stored_matrix.modes if modes is None or m in modes]
    island = {m.id: m for m in matrix.columns}

    def passes(s: Scenario, m: str) -> bool:
        cell = matrix.cell(s, island[m]) if m in island else None
        return stored_matrix.passes.get((s.id, m), False) if cell is None else cell.passed

    before = sum(any(stored_matrix.passes.get((s.id, m), False) for m in names) for s in matrix.rows)
    return before, sum(any(passes(s, m) for m in names) for s in matrix.rows)


def write_switched(e3_matrix: str | Path, matrix: Matrix[Scenario, Mode], path: str | Path) -> None:
    """The matrix of an E3 run with the cells of the island modes as ``matrix`` has them, in the same layout."""
    island = {m.id: m for m in matrix.columns}
    rows = {s.id: s for s in matrix.rows}
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(e3_matrix, encoding="utf-8", newline="") as source, open(path, "w", encoding="utf-8", newline="") as target:
        reader, out = csv.reader(source), csv.writer(target, lineterminator="\n")
        head = next(reader)
        out.writerow(head)
        modes = [name.rstrip("*") for name in head[sc_factor.META:]]
        for line in reader:
            texts = [e2.cell_text(matrix.cell(rows[line[0]], island[m])) if m in island and text else text for m, text in zip(modes, line[sc_factor.META:])]
            out.writerow([*line[:sc_factor.META - 1], int(any(t.startswith("P") for t in texts)), *texts])


def run_droop(e3_directory: str | Path, cases_root: str | Path, sections_root: str | Path, out: str | Path | None, *, config: Mapping[str, Any], topologies: Sequence[str] = TOPOLOGIES, sections: Sequence[str] | None = None, processes: int = 1, percent: float | None = None, work: str | Path | None = None) -> dict[str, Any]:
    """The droop power flow over the island modes of every topology, held against the E3 run in ``e3_directory``.

    With ``work`` the matrices are written there as they would be with the
    island modes balanced by droop, and the cover and ranking of E4 are
    made of them (``if_the_matrix_were_switched``). That is a comparison:
    the matrices and the ranking of the study stay those of E3.
    """
    check_run(e3_directory, config)
    cfg = with_droop(config, percent)
    cover = e4.run(e3_directory, cases_root, sections_root, None, config=config, topologies=topologies, with_motor_start=False)
    rows: list[dict[str, Any]] = []
    per_topology: dict[str, Any] = {}
    for t in topologies:
        matrix = island_matrix(t, cases_root, sections_root, cfg, sections=sections, processes=processes)
        here = droop_rows(t, matrix, stored_cells(e3_directory, t))
        rows += here
        stored_matrix = e4.Stored(Path(e3_directory) / t / "matrix.csv")
        before, after = scenarios_covered(matrix, stored_matrix)
        per_topology[t] = {**droop_summary(here, cfg), "island_modes": [m.id for m in matrix.columns], "scenarios_covered_e3": before, "scenarios_covered_with_droop_in_island_modes": after}
        modes = [m["mode"] for m in cover["topologies"][t]["modes"]]
        a, b = scenarios_covered(matrix, stored_matrix, modes)
        per_topology[t].update({"cover_modes_e3": modes, "scenarios_covered_by_the_cover_e3": a, "scenarios_covered_by_the_cover_with_droop": b})
        if work is not None:
            write_switched(Path(e3_directory) / t / "matrix.csv", matrix, Path(work) / t / "matrix.csv")
    differences = [r for r in rows if r["islands_sharing"] and r["passed_balancing_source"] != r["passed_droop"]]
    switched = None
    if work is not None:
        after = e4.run(work, cases_root, sections_root, None, config=config, topologies=topologies, with_motor_start=False)
        describe = lambda found: {  # noqa: E731
            "order_and_levels": "".join(f" >[{r['separated_from_previous_by']}] {r['topology']}" if r["rank"] > 1 else r["topology"] for r in found["ranking"]),
            "topologies": {t: {"modes": [m["mode"] for m in found["topologies"][t]["modes"]], **{k: found["topologies"][t][k] for k in ("scenarios_covered", "mode_count", "switch_count", "weighted_exposure_h")}} for t in topologies},
        }
        switched = {"e3": describe(cover), "with_droop": describe(after)}
        switched["order_changes"] = [r["topology"] for r in cover["ranking"]] != [r["topology"] for r in after["ranking"]]
        best = cover["best_topology"]
        switched["cover_of_the_best_topology_changes"] = set(switched["e3"]["topologies"][best]["modes"]) != set(switched["with_droop"]["topologies"][best]["modes"])
    summary = {
        "study": "E6 droop power flow off grid: frequency deviation and shares (recorded), verdicts against the balancing source of E3",
        "droop_percent": cfg["droop"]["droop_percent"],
        "if_the_matrix_were_switched": switched,
        "all": droop_summary(rows, cfg),
        "topologies": per_topology,
        "sections": "all" if sections is None else sorted(sections),
        **_manifest(e3_directory, cases_root, sections_root, topologies, cfg, ("matrix.csv", "cells.csv")),
    }
    if out is not None:
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        e4._write_rows(out / "droop.csv", rows)
        _write_table(out / "droop_differences.csv", differences, list(rows[0]) if rows else [])
        (out / "droop_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return summary


def _write_table(path: Path, rows: Sequence[Mapping[str, Any]], columns: Sequence[str]) -> None:
    """A table that names its columns also when there is nothing to list."""
    if rows:
        e4._write_rows(path, rows)
    else:
        path.write_text(",".join(columns) + "\n", encoding="utf-8")


def _manifest(e3_directory, cases_root, sections_root, topologies, config, names) -> dict[str, Any]:
    e3_directory = Path(e3_directory)
    case_files, section_files = e2.input_files(cases_root, sections_root, topologies)
    return provenance.manifest(
        inputs={
            "e3": {"files": provenance.hash_files(e3_directory, [e3_directory / t / name for t in topologies for name in names])},
            "cases": {"commit": provenance.git_commit(cases_root), "files": provenance.hash_files(cases_root, case_files)},
            "sections": {"commit": provenance.git_commit(sections_root), "files": provenance.hash_files(sections_root, [*section_files, Path(sections_root) / WEIGHTS_FILE])},
        },
        config_snapshot=config_module.snapshot(dict(config)),
        extra={"basis": provenance.basis()},
    )


# --- static voltage stability margin ------------------------------------------

def scaled(dispatch_mw: Mapping[str, float], network: NetworkModel, factor: float) -> dict[str, float]:
    """The dispatch with every load and motor at ``factor`` times its active power; the sources as they are.

    The reactive power of a load follows its active power (the P/Q ratio of
    the network file), that of a motor its loading: the power factor stays.
    """
    demand = {e.id for e in network.of_kind("load", "motor")}
    return {k: v * factor if k in demand else v for k, v in dispatch_mw.items()}


def load_margin(network: NetworkModel, state: State, dispatch_mw: Mapping[str, float], contingency, *, config: Mapping[str, Any], kernel: Kernel, voltage_tier: str = "normal") -> dict[str, Any]:
    """The largest factor on all loads at which the case still has a solution, by bisection.

    The case is first solved with its controls. Taps, capacitor steps and
    the reactive set-points of grid-connected storage converters are then
    frozen; the sources keep their rules (balancing source, storage
    converters regulating their bus within their reactive limits). A factor
    the direct solve does not reach is tried again with the kernel's
    continuation in the load level before it counts as without a solution.
    The factor returned has a solution and the factor ``resolution`` above
    it has none, unless ``max_factor`` itself has one (``at_cap``).
    """
    rule = config["voltage_stability"]
    top, resolution = float(rule["max_factor"]), float(rule["resolution"])
    base, settled, _ = solve_with_controls(network, state, dispatch_mw, contingency, config=config, kernel=kernel, voltage_tier=voltage_tier)
    out: dict[str, Any] = {"factor": None, "margin_percent": None, "at_cap": False, "solves": 0, "note": ""}
    if not base.converged:
        out["note"] = "not solved: " + ";".join(base.topology.violations) if not base.solved else "no solution at the load of the section"
        return out
    frozen = State(dict(settled.taps), dict(settled.capacitors), dict(state.switches), dict(settled.converter_q))
    retry = None
    if rule["retry_init"] != "none" and config["controls"]["island_bess"] != "pv_with_q_limits":
        retry = copy.deepcopy(dict(config))
        retry["solve"]["power_flow"].update({"init": rule["retry_init"], "max_iteration": int(rule["retry_max_iteration"])})

    def solvable(factor: float):
        out["solves"] += 1
        result, _ = solve(network, frozen, scaled(dispatch_mw, network, factor), contingency, config=config, kernel=kernel)
        if not result.converged and retry is not None:
            out["solves"] += 1
            result, _ = solve(network, frozen, scaled(dispatch_mw, network, factor), contingency, config=retry, kernel=kernel)
        return result if result.converged else None

    last = solvable(1.0)
    if last is None:
        out["note"] = "no solution with the controls frozen"
        return out
    low, high = 1.0, top
    at_top = solvable(top)
    if at_top is not None:
        low, last, out["at_cap"] = top, at_top, True
    while not out["at_cap"] and high - low > resolution:
        middle = 0.5 * (low + high)
        found = solvable(middle)
        if found is None:
            high = middle
        else:
            low, last = middle, found
    judged = {b: v for b, v in last.bus_vm_pu.items() if criteria.voltage_judged(network, b, config)}
    weakest = min(sorted(judged), key=judged.get, default="")
    out.update({"factor": low, "margin_percent": 100.0 * (low - 1.0), "vm_min_pu_at_factor": judged.get(weakest), "vm_min_bus_at_factor": weakest})
    return out


def _margin_chunk(args: tuple) -> list[dict[str, Any]]:
    topology, cases_root, sections_root, config, section_ids, modes = args
    kernel = Kernel.from_cases(cases_root)
    matrix = e2.build_matrix(topology, cases_root, sections_root, config, sections=section_ids, kernel=kernel)
    network = NetworkModel(read_network(Path(cases_root) / TOPOLOGY_DIR / topology / "network.json", config), config)
    rows = []
    for scenario, mode in matrix.pairs():
        if mode.id not in modes:
            continue
        tier = e2.voltage_tier(scenario, dispatch_matches(scenario.section, scenario.availability, config), config)
        found = load_margin(network, network.initial_state(mode.switches, config=config), scenario.section.dispatch_mw, scenario.event, config=config, kernel=kernel, voltage_tier=tier)
        rows.append({"topology": topology, "scenario": scenario.id, "section": scenario.section.id, "availability": scenario.availability, "event": scenario.event.id, "mode": mode.id, "pcc": mode.pcc, **found})
    return rows


def run_margin(e3_directory: str | Path, cases_root: str | Path, sections_root: str | Path, out: str | Path | None, *, config: Mapping[str, Any], topologies: Sequence[str] = TOPOLOGIES, sections: Sequence[str] | None = None, processes: int = 1, chunk: int = 2, topology: str | None = None, modes: Sequence[str] | None = None) -> dict[str, Any]:
    """The load margin of every cell of the best topology in the modes of its minimum cover.

    The best topology and its cover are those of E4 on the E3 run in
    ``e3_directory``; ``topology`` and ``modes`` name them directly instead
    (a partial run, a test).
    """
    check_run(e3_directory, config)
    if topology is None or modes is None:
        cover = e4.run(e3_directory, cases_root, sections_root, None, config=config, topologies=topologies, with_motor_start=False)
        topology = cover["best_topology"]
        modes = [m["mode"] for m in cover["topologies"][topology]["modes"]]
    ids = [s.id for s in read_sections(Path(sections_root) / SECTIONS_FILE)] if sections is None else list(sections)
    jobs = [(topology, str(cases_root), str(sections_root), dict(config), ids[i:i + chunk], list(modes)) for i in range(0, len(ids), chunk)]
    if processes > 1 and len(jobs) > 1:
        with ProcessPoolExecutor(max_workers=processes) as pool:
            parts = list(pool.map(_margin_chunk, jobs))
    else:
        parts = list(map(_margin_chunk, jobs))
    stored = e4.Stored(Path(e3_directory) / topology / "matrix.csv")
    rows = [{**r, "passed_e3": int(stored.passes.get((r["scenario"], r["mode"]), False))} for part in parts for r in part]
    with_margin = [r for r in rows if r["margin_percent"] is not None]
    lowest = sorted(with_margin, key=lambda r: (r["margin_percent"], r["scenario"], r["mode"]))[:int(config["voltage_stability"]["report_lowest"])]
    passing = [r for r in with_margin if r["passed_e3"]]
    summary = {
        "study": "E6 static voltage stability margin: the load factor up to which a cell has a solution (recorded)",
        "topology": topology, "modes": list(modes),
        "cells": len(rows), "cells_with_a_margin": len(with_margin), "cells_at_the_cap": sum(r["at_cap"] for r in rows),
        "cells_without_a_state": len(rows) - len(with_margin),
        "lowest_margin_percent": lowest[0]["margin_percent"] if lowest else None,
        "lowest": [{k: r[k] for k in ("scenario", "mode", "pcc", "margin_percent", "vm_min_pu_at_factor", "vm_min_bus_at_factor", "passed_e3")} for r in lowest],
        "lowest_among_cells_passing_e3": [{k: r[k] for k in ("scenario", "mode", "pcc", "margin_percent", "vm_min_pu_at_factor", "vm_min_bus_at_factor")} for r in sorted(passing, key=lambda r: (r["margin_percent"], r["scenario"], r["mode"]))[:int(config["voltage_stability"]["report_lowest"])]],
        "power_flows_asked": sum(r["solves"] for r in rows),
        "sections": "all" if sections is None else sorted(sections),
        **_manifest(e3_directory, cases_root, sections_root, [topology], config, ("matrix.csv",)),
    }
    if out is not None:
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        e4._write_rows(out / "margin.csv", [{k: (int(v) if isinstance(v, bool) else v) for k, v in r.items()} for r in rows])
        (out / "margin_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return summary
