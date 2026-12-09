"""E2: the survival matrix of each topology, without controls (framework 9.4).

Rows are scenarios (section x grid availability x event), columns are the
modes of the topology, and a cell says whether the mode survives the
scenario, which criterion decides if it does not, and with what margin.

The columns are every combination of ties and PCC state. Whether a
combination is allowed is judged on the network after the event, by the
interlock criterion: a combination that is forbidden with everything in
service fails every scenario without an event, and may pass one whose event
breaks the ring that forbids it.
"""

from __future__ import annotations

import csv
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import config as config_module
from . import criteria, provenance
from .inputs import (
    SECTIONS_FILE, TOPOLOGIES, TOPOLOGY_DIR, Mode, Scenario, Section, dispatch_matches,
    read_availability, read_events, read_json, read_modes, read_network, read_sections, scenarios,
)
from .kernel import BUILDER_RELATIVE, Kernel
from .matrix import Cell, Matrix, cell_from_verdicts
from .model import NetworkModel
from .control import capacitor_step_effect, solve_with_controls

MISMATCH = "事故后未再调度"
MATCH = "匹配"

ISLAND = "ISLAND"
# kept with a cell for e3.tap_range, and left out of cells.csv
TAP_RANGE_KEYS = ("tap_abs_max", "tap_rounds_max", "tap_blocked")
DROOP_EXACT = "droop_exact"  # the frequency deviations of a cell as solved, not rounded; left out of cells.csv


def voltage_tier(scenario: Scenario, matched: bool, config: Mapping[str, Any]) -> str:
    """Which voltage band a scenario is judged by."""
    when = config["voltage"]["post_contingency_applies_when"]
    post = ("event_not_none" in when and scenario.event.id != "NONE") or ("dispatch_mismatch" in when and not matched)
    return "post_contingency" if post else "normal"


SCOPES = ("all", "island_modes", "grid_connected_modes", "normal_tier")


def in_scope(scope: str, scenario: Scenario, mode: Mode, config: Mapping[str, Any]) -> bool:
    """Whether a cell belongs to a part of the matrix: every cell, a kind of mode, or the cells judged by the normal band."""
    if scope == "all":
        return True
    if scope == "island_modes":
        return mode.pcc == ISLAND
    if scope == "grid_connected_modes":
        return mode.pcc != ISLAND
    if scope == "normal_tier":
        return voltage_tier(scenario, dispatch_matches(scenario.section, scenario.availability, config), config) == "normal"
    raise ValueError(f"unknown scope {scope!r}; one of {SCOPES}")


def make_judge(network: NetworkModel, kernel: Kernel, config: Mapping[str, Any], judged: Sequence[criteria.Criterion] = criteria.E2_CRITERIA, short_circuit: Mapping[tuple[str, str], Any] | None = None, *, reuse: bool = False):
    """The judge of a survival matrix: solve the case from the initial state, apply the criteria.

    With ``controls.enabled`` the control loops act before the criteria are
    applied, and what they did is recorded. ``short_circuit`` is an Ik max
    scan by (mode ID, event ID), for the short-circuit criterion.

    A cell is a function of the section, the event, the mode and the
    voltage tier: the state of the external grids of a scenario only says
    which modes are allowed and which tier applies. With ``reuse`` a cell
    solved once is given again for every scenario with the same four, so
    a mode off grid is solved once for the four grid states and not four
    times. Every case starts from the initial state and the power flow
    from the same start, so the cells are the ones a judge without
    ``reuse`` makes.
    """
    solved: dict[tuple[str, str, str, str], Cell] = {}
    controlled = bool(config["controls"]["enabled"])
    levels = {float(x) for x in config["voltage"]["judged_levels_kv"]}

    def extremes(vm: Mapping[str, float], judged_only: bool = True) -> tuple[float | None, float | None]:
        """Lowest and highest voltage: of the judged buses, or of the buses of the judged levels that are not judged."""
        here = [v for b, v in vm.items() if network.vn_kv[b] in levels and b not in network.grid_buses
                and criteria.voltage_judged(network, b, config) == judged_only]
        return (min(here), max(here)) if here else (None, None)

    def judge(scenario: Scenario, mode: Mode) -> Cell:
        matched = dispatch_matches(scenario.section, scenario.availability, config)
        tier = voltage_tier(scenario, matched, config)
        if not reuse:
            return solve_cell(scenario, mode, tier)
        key = (scenario.section.id, scenario.event.id, mode.id, tier)
        if key not in solved:
            solved[key] = solve_cell(scenario, mode, tier)
        return solved[key]

    def solve_cell(scenario: Scenario, mode: Mode, tier: str) -> Cell:
        state = network.initial_state(mode.switches, config=config)
        result, state_out, log = solve_with_controls(network, state, scenario.section.dispatch_mw, scenario.event, config=config, kernel=kernel, voltage_tier=tier)
        found = None if short_circuit is None else short_circuit[(mode.id, scenario.event.id)]
        # framework 5.1 and 5.2: what switching one capacitor group does to the voltages
        effect = capacitor_step_effect(network, state, state_out, result, scenario.section.dispatch_mw, scenario.event, config=config, kernel=kernel) if controlled else None
        verdicts = criteria.judge(criteria.Case(network, result, config, tier, found, effect), judged)
        topology = result.topology
        low, high = extremes(result.bus_vm_pu)
        low_other, high_other = extremes(result.bus_vm_pu, judged_only=False)
        record = {
            "voltage_tier": tier,
            "islands": sum(i.energized for i in topology.islands),
            "references": ";".join(f"{i.reference[1]}" for i in topology.islands if i.reference),
            "earthing_in_service": ";".join(z for i in topology.islands for z in i.earthing_in_service),
            "separated": ";".join(topology.separated),
            "started": ";".join(topology.started),
            "unserved": ";".join(sorted(k for k, on in result.served.items() if not on)),
            "vm_min_pu": low,
            "vm_max_pu": high,
            "vm_min_not_judged_pu": low_other,  # buses of the judged levels the criterion leaves out (ends of collector lines)
            "vm_max_not_judged_pu": high_other,
            "line_loading_max_percent": max(result.line_loading_percent.values(), default=None),
            "trafo_loading_max_percent": max(criteria.judged_transformers(config, result.trafo_loading_percent).values(), default=None),
            "loss_mw": result.loss_mw,
            "grid_p_mw": sum(p for p, _ in result.grid_pq.values()) if result.grid_pq else None,
            "grid_q_mvar": sum(q for _, q in result.grid_pq.values()) if result.grid_pq else None,
            "switches_changed": ";".join(f"{k}={int(v)}" for k, v in sorted(state_out.switches.items()) if state.switches.get(k) != v),
        }
        if controlled:
            low0, high0 = extremes(log.before.bus_vm_pu)
            p, q = record["grid_p_mw"], record["grid_q_mvar"]
            record.update({
                "vm_min_before_control_pu": low0,  # framework 5.2: the voltage before the controls act
                "vm_max_before_control_pu": high0,
                "capacitors_in": ";".join(sorted(c for c, on in state_out.capacitors.items() if on and c in result.capacitors_available)),
                "taps": ";".join(f"{t}={state_out.taps[t]}" for t in config["tap_control"]["transformers"] if state_out.taps.get(t)),
                "control_rounds": log.rounds,
                "control_solves": log.solves,
                "control_at_rest": log.converged,
                "control_notes": ";".join(log.notes),
                # storage converters regulating their 35 kV bus: per group whether the bus is held, and who is at a reactive limit
                "bess_regulation": ";".join(f"{g['bus']}:{'held' if g['held'] else 'not held'}" + (f"({','.join(g['at_limit'])} at limit)" if g["at_limit"] else "") for g in result.regulation),
                # grid connected: reactive power the storage converters feed in to make up what the capacitors leave
                "grid_bess_q_mvar": sum(state_out.converter_q.values()) if result.grid_pq else None,
                "pcc_q_allowed_mvar": None if p is None else criteria.pcc_reactive_limit(p, config),
                "pcc_power_factor": None if p is None or (p == 0.0 and q == 0.0) else abs(p) / (p * p + q * q) ** 0.5,
                "ik_max_ka": None if found is None else max(found.ik_ka.values(), default=None),
                "ip_max_ka": None if found is None else max(found.ip_ka.values(), default=None),
            })
            fmt = lambda x: "" if x is None else f"{x:+.6f}"  # noqa: E731
            record.update({
                "cap_step_dv_max_pu": None if effect is None else effect["dv_max_pu"],
                "cap_step_dv_max_step": "" if effect is None else effect["dv_max_step"],
                "cap_step_dv_judged_pu": None if effect is None else effect["dv_judged_pu"],  # grid connected: corrected for the grid's impedance
                "cap_step_dv_judged_step": "" if effect is None else effect["dv_judged_step"],
                "cap_step_correction_pu": None if effect is None else effect["correction_pu"],
                "cap_step_dv_own_bus_max_pu": None if effect is None else effect["dv_own_bus_max_pu"],
                "cap_step_dv_own_bus_max_step": "" if effect is None else effect["dv_own_bus_max_step"],
                "cap_step_solves": 0 if effect is None else effect["solves"],
                "cap_step_not_converged": 0 if effect is None else effect["not_converged"],
                "cap_steps": "" if effect is None else ";".join(
                    f"{s['capacitor']}:{s['direction']}:{fmt(s.get('dv_own_bus_pu'))}:{fmt(s.get('dv_max_pu'))}@{s.get('dv_max_bus', '')}" if s["converged"] else f"{s['capacitor']}:{s['direction']}:no solution"
                    for s in effect["steps"]),
            })
            record.update({k: int(getattr(log, k)) for k in TAP_RANGE_KEYS})
        if config["droop"]["enabled"]:
            record.update(droop_record(result, scenario.section.dispatch_mw, config))
        return cell_from_verdicts(verdicts, config["binding_order"], record)

    return judge


def droop_record(result: Any, dispatch_mw: Mapping[str, float], config: Mapping[str, Any]) -> dict[str, Any]:
    """What the droop power flow leaves of a cell (framework 5.2): recorded, not judged.

    One entry per island off grid, in the order of their balancing sources,
    joined by ``;``: the steady-state frequency deviation in Hz and the
    active power of every source on droop. ``droop_flag`` names the islands
    whose deviation is beyond ``droop.flag_abs_df_hz`` or that have no
    frequency within the limits of their sources. ``droop_balance_mw`` is
    what the sources and grids feed in less the demand served and the
    losses, which is zero up to the tolerance of the solve.
    """
    solved = [d for d in result.droop if "p_mw" in d]
    exact = tuple((d["reference"], d["df_hz"], bool(d["single"])) for d in solved)
    balance = None
    if result.converged:
        demand = -sum(float(dispatch_mw.get(k, 0.0)) for k, on in result.served.items() if on)
        balance = sum(p for p, _ in result.source_pq.values()) + sum(p for p, _ in result.grid_pq.values()) - demand - result.loss_mw
    return {
        "droop_islands": len(solved),
        "droop_islands_sharing": sum(not d["single"] for d in solved),  # with two or more sources on droop
        **_droop_frequency(exact, config),
        "droop_p_mw": ";".join(",".join(f"{u}={d['p_mw'][u]:.6f}" for u in d["units"]) for d in solved),
        "droop_p0_mw": ";".join(",".join(f"{u}={d['p0_mw'][u]:.6f}" for u in d["units"]) for d in solved),
        "droop_at_limit": ";".join(",".join(d["at_limit"]) for d in solved),
        # photovoltaic plants turned down because every source on droop was at its lower limit (droop.curtailment)
        "droop_curtailed_mw": ";".join(",".join(f"{k}={v:.6f}" for k, v in sorted(d["curtailed_mw"].items())) for d in solved),
        "droop_curtailed_total_mw": sum(v for d in solved for v in d["curtailed_mw"].values()),
        "droop_balance_mw": balance,
        DROOP_EXACT: exact,
    }


def _droop_frequency(exact: Sequence[tuple[str, float | None, bool]], config: Mapping[str, Any]) -> dict[str, Any]:
    """The entries of the droop record that hold a frequency, from (balancing source, deviation in Hz, one source only) per island."""
    limit = float(config["droop"]["flag_abs_df_hz"])
    return {
        "droop_df_hz": ";".join(f"{reference}:" + ("" if df is None else f"{df:+.6f}") for reference, df, _ in exact),
        "droop_abs_df_max_hz": max((abs(df) for _, df, _ in exact if df is not None), default=None),
        "droop_abs_df_max_sharing_hz": max((abs(df) for _, df, single in exact if df is not None and not single), default=None),  # over the islands with two or more sources on droop
        "droop_flag": ";".join(f"{reference}:{'no frequency within the limits' if df is None else 'beyond the band'}" for reference, df, _ in exact if df is None or abs(df) > limit),
    }


def droop_record_scaled(record: Mapping[str, Any], factor: float, config: Mapping[str, Any]) -> dict[str, Any]:
    """The droop record of a cell with every droop ``factor`` times the one it was solved with; ``config`` holds the band of the flag.

    A source on droop feeds in P = P0 - (Pn / R) * df / fn within its
    limits. With all R times one factor the same shares solve the same
    equations at df times that factor: the power flow, the sources at a
    limit and the verdicts stay, and only the deviation moves.
    """
    exact = tuple((reference, None if df is None else df * factor, single) for reference, df, single in record[DROOP_EXACT])
    return {**record, **_droop_frequency(exact, config), DROOP_EXACT: exact}


def build_matrix(
    topology: str, cases_root: str | Path, sections_root: str | Path, config: Mapping[str, Any], *,
    sections: Sequence[str] | None = None, kernel: Kernel | None = None,
    judged: Sequence[criteria.Criterion] = criteria.E2_CRITERIA, short_circuit: Mapping[tuple[str, str], Any] | None = None,
    reuse: bool = False, scope: str = "all",
) -> Matrix[Scenario, Mode]:
    """The survival matrix of one topology, not yet evaluated.

    ``scope`` leaves out the cells that are not asked for (:func:`in_scope`);
    ``reuse`` solves a case once for all scenarios that share it (:func:`make_judge`).
    """
    if scope not in SCOPES:
        raise ValueError(f"unknown scope {scope!r}; one of {SCOPES}")
    base = Path(cases_root) / TOPOLOGY_DIR
    network = NetworkModel(read_network(base / topology / "network.json", config), config)
    modes = read_modes(base / topology / "modes.csv", network.pcc_switches, legal_only=config["scenario"]["mode_columns"] == "legal_before_contingency")
    events = read_events(base / topology / "n1.csv")
    availability = read_availability(base / "grid_availability.json")
    all_sections = read_sections(Path(sections_root) / SECTIONS_FILE)
    if sections is not None:
        chosen = [s for s in all_sections if s.id in set(sections)]
        if len(chosen) != len(set(sections)):
            raise KeyError(f"unknown sections among {sorted(sections)}")
        all_sections = chosen
    kernel = kernel or Kernel.from_cases(cases_root)
    return Matrix(
        scenarios(all_sections, availability, events),
        modes,
        make_judge(network, kernel, config, judged, short_circuit, reuse=reuse),
        applies=lambda scenario, mode: mode.pcc in availability[scenario.availability] and in_scope(scope, scenario, mode, config),
        key=lambda item: item.id,
    )


def _fmt(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float):
        return f"{value:.6f}"
    return str(value)


def cell_text(cell: Cell | None) -> str:
    """A cell in the wide table: ``P|margin`` or ``F:criterion|margin``; empty where the mode is not allowed."""
    if cell is None:
        return ""
    head = "P" if cell.passed else f"F:{cell.binding}"
    return f"{head}|{_fmt(cell.margin)}"


def summarise(matrix: Matrix[Scenario, Mode], config: Mapping[str, Any]) -> dict[str, Any]:
    cells = list(matrix.cells.values())
    counts = matrix.counts()
    failing = [c for c in cells if not c.passed]
    legal = [m for m in matrix.columns if m.legal_before_contingency]
    by_class: dict[str, dict[str, int]] = {}
    for scenario in matrix.rows:
        grid = "无外网" if scenario.availability in config["scenario"]["island_availability"] else "有外网"
        entry = by_class.setdefault(f"{scenario.event.category}|{grid}", {"scenarios": 0, "covered": 0})
        entry["scenarios"] += 1
        entry["covered"] += matrix.row_covered(scenario)
    return {
        "scenarios": counts["rows"],
        "modes": counts["columns"],
        "cells": counts["cells"],
        "cells_passed": counts["passed"],
        "cell_pass_rate": counts["passed"] / counts["cells"] if counts["cells"] else None,
        "modes_legal_before_contingency": sum(m.legal_before_contingency for m in matrix.columns),
        "cells_in_modes_legal_before_contingency": sum(matrix.cell(s, m) is not None for s in matrix.rows for m in legal),
        "cells_passed_in_modes_legal_before_contingency": sum((c := matrix.cell(s, m)) is not None and c.passed for s in matrix.rows for m in legal),
        "scenarios_covered_by_modes_legal_before_contingency": sum(any((c := matrix.cell(s, m)) is not None and c.passed for m in legal) for s in matrix.rows),
        "scenarios_covered": counts["rows_covered"],
        "scenario_coverage": counts["rows_covered"] / counts["rows"] if counts["rows"] else None,
        "scenarios_mismatched": sum(not dispatch_matches(s.section, s.availability, config) for s in matrix.rows),
        "failed_cells_by_binding_criterion": dict(sorted(Counter(c.binding for c in failing).items())),
        "failed_cells_by_criterion": dict(sorted(Counter(name for c in failing for name in c.failed).items())),
        "cells_failing_grounding": sum("grounding" in c.failed for c in cells),
        "coverage_by_class": dict(sorted(by_class.items())),
    }


def write(matrix: Matrix[Scenario, Mode], directory: str | Path, config: Mapping[str, Any]) -> None:
    """``matrix.csv`` (one row per scenario, one column per mode) and ``cells.csv`` (one row per cell)."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with open(directory / "matrix.csv", "w", encoding="utf-8", newline="") as stream:
        out = csv.writer(stream, lineterminator="\n")
        # a column marked * is a mode that is not legal with everything in service
        out.writerow(["scenario", "section", "availability", "event", "dispatch", "covered", *[m.id if m.legal_before_contingency else m.id + "*" for m in matrix.columns]])
        for s in matrix.rows:
            matched = dispatch_matches(s.section, s.availability, config)
            out.writerow([s.id, s.section.id, s.availability, s.event.id, MATCH if matched else MISMATCH, int(matrix.row_covered(s)), *[cell_text(matrix.cell(s, m)) for m in matrix.columns]])
    record_keys: list[str] = []
    names: list[str] = []
    for cell in matrix.cells.values():
        record_keys = [k for k in cell.record if k not in TAP_RANGE_KEYS and k != DROOP_EXACT]
        names = [v.criterion for v in cell.verdicts]
        break
    with open(directory / "cells.csv", "w", encoding="utf-8", newline="") as stream:
        out = csv.writer(stream, lineterminator="\n")
        out.writerow(
            ["scenario", "section", "availability", "event", "dispatch", "mode", "pcc", "passed", "binding", "margin", "failed", *record_keys]
            + [f"{c}_{part}" for c in names for part in ("margin", "detail")]
        )
        for s in matrix.rows:
            matched = dispatch_matches(s.section, s.availability, config)
            for m in matrix.columns:
                cell = matrix.cell(s, m)
                if cell is None:
                    continue
                by_name = {v.criterion: v for v in cell.verdicts}
                out.writerow(
                    [s.id, s.section.id, s.availability, s.event.id, MATCH if matched else MISMATCH, m.id, m.pcc, int(cell.passed), cell.binding or "", _fmt(cell.margin), ";".join(cell.failed)]
                    + [_fmt(cell.record.get(k)) for k in record_keys]
                    + [x for c in names for x in (_fmt(by_name[c].margin), by_name[c].detail if by_name[c].evaluated else f"({by_name[c].detail})")]
                )


def write_merged(stored_matrix: str | Path, matrix: Matrix[Scenario, Mode], path: str | Path) -> None:
    """A stored ``matrix.csv`` with the cells ``matrix`` has put in their place, in the same layout.

    ``matrix`` is one of the same scenarios and modes of which only a part
    was solved (``scope`` of :func:`build_matrix`), or of a part of the
    sections; a cell it does not have keeps the text of the stored matrix.
    """
    modes = {m.id: m for m in matrix.columns}
    rows = {s.id: s for s in matrix.rows}
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(stored_matrix, encoding="utf-8", newline="") as source, open(path, "w", encoding="utf-8", newline="") as target:
        reader, out = csv.reader(source), csv.writer(target, lineterminator="\n")
        head = next(reader)
        out.writerow(head)
        names = [name.rstrip("*") for name in head[6:]]
        for line in reader:
            texts = []
            for name, text in zip(names, line[6:]):
                cell = matrix.cell(rows[line[0]], modes[name]) if text and name in modes and line[0] in rows else None
                texts.append(text if cell is None else cell_text(cell))
            out.writerow([*line[:5], int(any(t.startswith("P") for t in texts)), *texts])


def input_files(cases_root: str | Path, sections_root: str | Path, topologies: Sequence[str]) -> tuple[list[Path], list[Path]]:
    base = Path(cases_root) / TOPOLOGY_DIR
    cases = [Path(cases_root) / BUILDER_RELATIVE, base / "grid_availability.json"]
    cases += [base / t / name for t in topologies for name in ("network.json", "modes.csv", "n1.csv")]
    return cases, [Path(sections_root) / SECTIONS_FILE]


def _one(args: tuple) -> tuple[str, dict[str, Any]]:
    topology, cases_root, sections_root, config, sections, out = args
    matrix = build_matrix(topology, cases_root, sections_root, config, sections=sections).evaluate()
    if out is not None:
        write(matrix, Path(out) / topology, config)
    return topology, summarise(matrix, config)


def run(cases_root: str | Path, sections_root: str | Path, out: str | Path | None, *, config: Mapping[str, Any] | None = None, topologies: Sequence[str] = TOPOLOGIES, sections: Sequence[str] | None = None, processes: int = 1) -> dict[str, Any]:
    """Evaluate the matrices, write them under ``out`` and return the summary."""
    config = config_module.without_controls(config_module.load() if config is None else dict(config))
    jobs = [(t, str(cases_root), str(sections_root), config, sections, None if out is None else str(out)) for t in topologies]
    if processes > 1 and len(jobs) > 1:
        with ProcessPoolExecutor(max_workers=min(processes, len(jobs))) as pool:
            results = dict(pool.map(_one, jobs))
    else:
        results = dict(map(_one, jobs))
    case_files, section_files = input_files(cases_root, sections_root, topologies)
    summary = {
        "study": "E2 survival matrix, no controls",
        "topologies": {t: results[t] for t in topologies},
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
