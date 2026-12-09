"""E5: the conclusions of the study against each assumed value, one at a time (framework 9.4 and 11).

Every case of ``sensitivity.cases`` names an assumption, the values to try
in its place and how much has to be done again:

``rejudge``
    The value only moves a limit. The matrices of the E3 run are judged
    again from their ``cells.csv`` (:func:`rejudge`); no power flow.
``rescan``
    The value moves the short-circuit currents, or the correction of the
    capacitor step for the grid's impedance. The Ik max scan is repeated
    (mode x event, no power flow) and the matrices are judged again.
``recompute``
    The value moves what the controls do. The matrices are solved again,
    as far as the value reaches (:func:`part_to_solve`): a value read only
    with a grid in service leaves the island modes as E3 has them, a value
    of the normal voltage band leaves the cells of the other band, and
    another range of the tap changers leaves every cell if the tap control
    of the E3 run never came near either range. The cells left alone are
    taken from the matrix of the E3 run; ``full`` solves every cell.
``motor``
    The value only enters the motor-start check, which is no part of the
    cover or the ranking; that check is repeated on the matrices of E3.
``droop``
    The droop power flow is recorded, not judged; :mod:`perunit_study.e6`
    repeats it and this module only lists the case.

After each, the cover and the ranking of E4 are made again and held
against those of the E3 run: whether the order of the topologies changes,
whether the minimum cover of the best topology changes, and by how much the
coverage and the weighted exposure move. An assumption is ``sensitive`` if
the order or that cover changes for one of its values, else ``robust``.
No combinations and no sampling.
"""

from __future__ import annotations

import copy
import csv
import json
import shutil
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import config as config_module
from . import criteria, e2, e3, e4, provenance, sc, sc_factor
from .inputs import TOPOLOGIES, TOPOLOGY_DIR, read_network
from .matrix import Verdict, cell_from_verdicts
from .model import NetworkModel

META = sc_factor.META
ROBUST, SENSITIVE = "robust", "sensitive"
TOLERANCE = 2.5e-6  # two numbers of cells.csv, each rounded to six decimals


def cases(config: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {name: spec for name, spec in config["sensitivity"]["cases"].items() if isinstance(spec, Mapping)}


def variant_config(config: Mapping[str, Any], variant: Mapping[str, Any]) -> dict[str, Any]:
    """The configuration with the values of one variant: ``set`` by dotted key, ``input_overrides`` for the network file."""
    body = copy.deepcopy(dict(config))
    for path, value in variant.get("set", {}).items():
        *parents, last = path.split(".")
        at = body
        for key in parents:
            at = at[key]
        if last not in at:
            raise config_module.ConfigError(f"sensitivity: the configuration has no key {path}")
        at[last] = copy.deepcopy(value)
    if "input_overrides" in variant:
        body["input_overrides"] = copy.deepcopy(variant["input_overrides"])
    return config_module.check(body)


# Where the configuration is read, by key: the part of the matrix a value of that key can change.
# A key that is not listed, or keys of different parts, need the whole matrix.
REACH = {
    "pcc_power_factor_min.value": "grid_connected_modes",  # the capacitor control and the criterion at a PCC: no PCC off grid
    "voltage.normal.35": "normal_tier", "voltage.normal.10": "normal_tier",  # the band of the cells that are judged by it
}
TAP_RANGE_KEY = "tap_control.steps_each_side"


def part_to_solve(variant: Mapping[str, Any], e3_directory: Path, topologies: Sequence[str], *, full: bool = False) -> tuple[str | None, str]:
    """The part of the matrices a variant can change (a scope of :func:`e2.in_scope`, or ``None`` for no cell) and why.

    ``None`` is given for another range of the tap changers if the
    ``tap_range.json`` of every topology of the E3 run says that no cell
    depends on it (:func:`e3.same_with_tap_range`). An E3 run without that
    file is solved again.
    """
    keys = set(variant.get("set", {}))
    if full or "input_overrides" in variant or not keys:
        return "all", "every cell solved again"
    if keys == {TAP_RANGE_KEY}:
        files = [e3_directory / t / e3.TAP_RANGE_FILE for t in topologies]
        if all(p.is_file() for p in files):
            found = [json.loads(p.read_text(encoding="utf-8")) for p in files]
            if all(e3.same_with_tap_range(item, int(variant["set"][TAP_RANGE_KEY])) for item in found):
                furthest = max(item["tap_abs_max"] for item in found)
                return None, f"no cell solved again: the tap control of the E3 run went to step {furthest} at most and was never held back by its range, so this range gives the same matrices"
        return "all", "every cell solved again"
    scopes = {REACH.get(k, "all") for k in keys}
    scope = scopes.pop() if len(scopes) == 1 else "all"
    return scope, {"all": "every cell solved again", "grid_connected_modes": "the modes with a grid solved again, the island modes as in the E3 run", "normal_tier": "the cells judged by the normal band solved again, the others as in the E3 run"}[scope]


def capacitor_step_verdict(row: Mapping[str, str], network: NetworkModel, config: Mapping[str, Any]) -> Verdict:
    """The capacitor-step verdict of a stored cell with the correction for the grid's impedance of ``config``.

    ``cells.csv`` holds, for every step, the largest change at any bus.
    The corrected change adds the same amount at every bus, with the sign
    of the step, so its largest value is the stored one plus the
    correction as long as that change has the sign of the step (a group
    switched in raises the voltages). :func:`rejudge` checks this against
    the stored verdict where the correction is that of the E3 run.
    """
    rule = config["capacitor_step"]
    if not row["cap_steps"]:
        return Verdict("capacitor_step", True, None, "no capacitor step", evaluated=False)
    s_grid = None
    if row["pcc"] != "ISLAND" and rule["grid_connected_correction"] == "q_step_over_grid_short_circuit_power":
        s_grid = next(float(g[rule["grid_short_circuit_power"]]) for g in network.grids.values() if g["switch_id"] == network.pcc_switches[row["pcc"]])
    worst = None
    for text in row["cap_steps"].split(";"):
        capacitor, direction, *rest = text.split(":")
        if rest == ["no solution"]:
            continue
        change = float(rest[1].partition("@")[0])
        if s_grid is not None:
            change += (1.0 if direction == "in" else -1.0) * float(network.items[capacitor]["q_mvar_injected"]) / s_grid
        if worst is None or abs(change) > abs(worst):
            worst = change
    if worst is None:
        return Verdict("capacitor_step", True, None, "no capacitor step", evaluated=False)
    limit = float(rule["max_abs_dv_pu"])
    return Verdict("capacitor_step", abs(worst) <= limit, limit - abs(worst), f"{worst:+.4f} p.u.")


def rejudge(
    e3_directory: str | Path, out_directory: str | Path, network: NetworkModel,
    found: Mapping[tuple[str, str], sc.ShortCircuit], config: Mapping[str, Any], *, capacitor_step: bool = False,
    check_capacitor_step: NetworkModel | None = None, base_config: Mapping[str, Any] | None = None,
) -> dict[str, int]:
    """Write the matrix of one topology again: short-circuit verdicts of ``found``, the others as stored.

    With ``capacitor_step`` that verdict is made again too
    (:func:`capacitor_step_verdict`); ``check_capacitor_step`` and
    ``base_config`` are then the network and the configuration of the E3
    run. For every cell the verdict made from the stored steps with those
    has to be the stored verdict, else the rule that lets the correction be
    added afterwards does not hold and this raises.
    """
    names = [c.__name__ for c in criteria.E3_CRITERIA]
    cells: dict[tuple[str, str], dict[str, str]] = {}
    with open(Path(e3_directory) / "cells.csv", encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            cells[(row["scenario"], row["mode"])] = row
    counts = {"cells": 0, "cells_passed": 0, "scenarios": 0, "scenarios_covered": 0, "cells_with_another_verdict": 0}
    out_directory = Path(out_directory)
    out_directory.mkdir(parents=True, exist_ok=True)
    with open(Path(e3_directory) / "matrix.csv", encoding="utf-8", newline="") as source, open(out_directory / "matrix.csv", "w", encoding="utf-8", newline="") as target:
        reader, out = csv.reader(source), csv.writer(target, lineterminator="\n")
        head = next(reader)
        out.writerow(head)
        modes = [name.rstrip("*") for name in head[META:]]
        event_at = head.index("event")
        for line in reader:
            texts, covered = [], False
            for mode, text in zip(modes, line[META:]):
                if not text:
                    texts.append("")
                    continue
                row = cells[(line[0], mode)]
                failed = set(filter(None, row["failed"].split(";")))
                verdicts = []
                for name in names:
                    margin = row[f"{name}_margin"]
                    stored = Verdict(name, name not in failed, float(margin) if margin else None)
                    if name == "short_circuit":
                        verdicts.append(sc.verdict(network, found[(mode, line[event_at])], config))
                    elif name == "peak_current":
                        verdicts.append(sc.peak_verdict(network, found[(mode, line[event_at])], config))
                    elif name == "capacitor_step" and capacitor_step:
                        # the stored verdict, moved by what the new correction changes: the rounding of cells.csv cancels
                        was = capacitor_step_verdict(row, check_capacitor_step, base_config)
                        if was.passed != stored.passed or (was.margin is None) != (stored.margin is None) or (was.margin is not None and abs(was.margin - stored.margin) > TOLERANCE):
                            raise RuntimeError(f"{line[0]} {mode}: the capacitor-step verdict made from the stored steps ({was.margin}) is not the stored one ({stored.margin})")
                        now = capacitor_step_verdict(row, network, config)
                        if now.margin is None:
                            verdicts.append(stored)
                        else:
                            margin_now = stored.margin + (now.margin - was.margin)
                            verdicts.append(Verdict(name, margin_now >= 0.0, margin_now, now.detail))
                    else:
                        verdicts.append(stored)
                cell = cell_from_verdicts(verdicts, config["binding_order"])
                texts.append(e2.cell_text(cell))
                covered = covered or cell.passed
                counts["cells"] += 1
                counts["cells_passed"] += cell.passed
                counts["cells_with_another_verdict"] += cell.passed != (row["passed"] == "1")
            counts["scenarios"] += 1
            counts["scenarios_covered"] += covered
            out.writerow([*line[:META - 1], int(covered), *texts])
    return counts


def cover_of(e3_directory: str | Path, cases_root: str | Path, sections_root: str | Path, config: Mapping[str, Any], topologies: Sequence[str], *, with_motor_start: bool = False) -> dict[str, Any]:
    """What E4 makes of a set of matrices, reduced to what is compared."""
    summary = e4.run(e3_directory, cases_root, sections_root, None, config=config, topologies=topologies, with_motor_start=with_motor_start)
    out: dict[str, Any] = {
        "order": [r["topology"] for r in summary["ranking"]],
        "order_and_levels": "".join(f" >[{r['separated_from_previous_by']}] {r['topology']}" if r["rank"] > 1 else r["topology"] for r in summary["ranking"]),
        "ranking": summary["ranking"], "topologies": {},
    }
    for t in topologies:
        result = summary["topologies"][t]
        out["topologies"][t] = {
            "modes": [m["mode"] for m in result["modes"]],
            **{k: result[k] for k in ("mode_count", "switch_count", "scenarios", "scenarios_covered", "coverage", "coverage_bus_fault", "coverage_other", "weighted_exposure_h", "uninterrupted_load", "retained_source_capacity", "margin")},
        }
        if "motor_start" in result:
            motor = result["motor_start"]
            low = [r["lowest_voltage_pu_in_cover_modes"] for r in motor["rows"] if r["lowest_voltage_pu_in_cover_modes"] is not None]
            out["topologies"][t]["motor_start"] = {
                "scenarios": motor["scenarios"], "scenarios_with_a_passing_cover_mode": motor["scenarios_with_a_passing_cover_mode"],
                "modes_needing_transient_review": sum(r["modes_needing_transient_review"] for r in motor["rows"]),
                "lowest_voltage_pu_in_cover_modes": min(low, default=None),
            }
    return out


def compare(base: Mapping[str, Any], variant: Mapping[str, Any]) -> dict[str, Any]:
    """The four findings for one variant, against the cover and ranking of the E3 run."""
    best = base["order"][0]
    order_changed = variant["order"] != base["order"]
    cover_changed = set(variant["topologies"][best]["modes"]) != set(base["topologies"][best]["modes"])
    row: dict[str, Any] = {
        "order": " > ".join(variant["order"]), "order_changed": int(order_changed),
        "order_and_levels": variant["order_and_levels"], "levels_changed": int(variant["order_and_levels"] != base["order_and_levels"]),
        "best_topology_of_the_base": best, "its_cover": ";".join(variant["topologies"][best]["modes"]), "its_cover_changed": int(cover_changed),
    }
    for t, now in variant["topologies"].items():
        was = base["topologies"][t]
        row.update({
            f"{t}_scenarios_covered": now["scenarios_covered"], f"{t}_change_of_scenarios_covered": now["scenarios_covered"] - was["scenarios_covered"],
            f"{t}_change_of_coverage": now["coverage"] - was["coverage"],
            f"{t}_weighted_exposure_h": now["weighted_exposure_h"], f"{t}_change_of_weighted_exposure_h": now["weighted_exposure_h"] - was["weighted_exposure_h"],
            f"{t}_mode_count": now["mode_count"],
        })
        if "motor_start" in now and "motor_start" in was:
            row.update({
                f"{t}_motor_scenarios_with_a_passing_cover_mode": now["motor_start"]["scenarios_with_a_passing_cover_mode"],
                f"{t}_motor_lowest_voltage_pu": now["motor_start"]["lowest_voltage_pu_in_cover_modes"],
                f"{t}_motor_change_of_lowest_voltage_pu": None if None in (now["motor_start"]["lowest_voltage_pu_in_cover_modes"], was["motor_start"]["lowest_voltage_pu_in_cover_modes"]) else now["motor_start"]["lowest_voltage_pu_in_cover_modes"] - was["motor_start"]["lowest_voltage_pu_in_cover_modes"],
                f"{t}_motor_modes_needing_transient_review": now["motor_start"]["modes_needing_transient_review"],
            })
    row["verdict"] = SENSITIVE if order_changed or cover_changed else ROBUST
    return row


def run(
    e3_directory: str | Path, cases_root: str | Path, sections_root: str | Path, out: str | Path | None, work: str | Path, *,
    config: Mapping[str, Any] | None = None, topologies: Sequence[str] = TOPOLOGIES, sections: Sequence[str] | None = None,
    processes: int = 1, only: Sequence[str] | None = None, full: bool = False,
) -> dict[str, Any]:
    """Every case of ``sensitivity.cases`` (or those named in ``only``); matrices go to ``work``, the findings to ``out``.

    ``sections`` has to name the sections of the E3 run if that was a
    partial one: a ``recompute`` solves those and no others. With ``full``
    a ``recompute`` solves every cell of every matrix, each on its own
    (no part taken from the E3 run, no case solved once for several
    scenarios); the matrices are the same either way.
    """
    config = config_module.load() if config is None else config
    e3_directory, work = Path(e3_directory), Path(work)
    sc_factor.factor_of_run(e3_directory, config)  # the E3 run is one of this configuration
    networks = {t: NetworkModel(read_network(Path(cases_root) / TOPOLOGY_DIR / t / "network.json", config), config) for t in topologies}
    # judged again with nothing changed, the matrices have to be those E3 wrote, capacitor step included
    for t in topologies:
        found = e3.short_circuit_scan(t, cases_root, config)[1]
        rejudge(e3_directory / t, work / "base" / t, networks[t], found, config, capacitor_step=True, check_capacitor_step=networks[t], base_config=config)
        if (work / "base" / t / "matrix.csv").read_bytes() != (e3_directory / t / "matrix.csv").read_bytes():
            raise RuntimeError(f"{t}: judged again with the configuration of the E3 run, the matrix is not the one E3 wrote")
    base = cover_of(e3_directory, cases_root, sections_root, config, topologies, with_motor_start=True)
    rows: list[dict[str, Any]] = []
    by_case: dict[str, Any] = {}
    for name, spec in cases(config).items():
        if only is not None and name not in only:
            continue
        method = spec["method"]
        by_case[name] = {"assumption": spec["assumption"], "method": method, "variants": {}}
        for label, variant in spec["variants"].items():
            head = {"case": name, "assumption": spec["assumption"], "variant": label, "method": method}
            if method == "droop":
                rows.append({**head, "verdict": "", "note": "recorded, not judged: see the droop results of e6"})
                continue
            cfg = variant_config(config, variant)
            directory = work / name / label
            counts: dict[str, Any] = {}
            if method == "motor":
                directory = e3_directory
            elif method in ("rejudge", "rescan"):
                for t in topologies:
                    network = NetworkModel(read_network(Path(cases_root) / TOPOLOGY_DIR / t / "network.json", cfg), cfg)
                    found = e3.short_circuit_scan(t, cases_root, cfg)[1]
                    counts[t] = rejudge(e3_directory / t, directory / t, network, found, cfg, capacitor_step=True, check_capacitor_step=networks[t], base_config=config)
            elif method == "recompute":
                scope, how = part_to_solve(variant, e3_directory, topologies, full=full)
                for t in topologies:
                    (directory / t).mkdir(parents=True, exist_ok=True)
                    if scope is None:
                        shutil.copyfile(e3_directory / t / "matrix.csv", directory / t / "matrix.csv")
                        counts[t] = {"cells_solved": 0}
                        continue
                    controlled, _ = e3.evaluate(t, cases_root, sections_root, cfg, sections=sections, processes=processes, reuse=not full, scope=scope, with_baseline=False)
                    if scope == "all":
                        e2.write(controlled, directory / t, cfg)
                        (directory / t / "cells.csv").unlink()
                    else:
                        e2.write_merged(e3_directory / t / "matrix.csv", controlled, directory / t / "matrix.csv")
                    counts[t] = {"cells_solved": len(controlled.cells)}
                counts["how"] = how
            else:
                raise config_module.ConfigError(f"sensitivity.cases.{name}.method = {method!r} is not implemented")
            found = cover_of(directory, cases_root, sections_root, cfg, topologies, with_motor_start=method == "motor" or bool(spec.get("motor")))
            rows.append({**head, **compare(base, found), "note": ""})
            by_case[name]["variants"][label] = {"values": {k: variant[k] for k in ("set", "input_overrides") if k in variant}, "cells": counts, **found}
        verdicts = {r["verdict"] for r in rows if r["case"] == name}
        by_case[name]["verdict"] = SENSITIVE if SENSITIVE in verdicts else ROBUST if ROBUST in verdicts else ""
    summary = {
        "study": "E5 sensitivity of the ranking and of the minimum cover to each assumption, one at a time",
        "base": base, "cases": by_case,
        "sensitive": sorted(n for n, c in by_case.items() if c["verdict"] == SENSITIVE),
        "robust": sorted(n for n, c in by_case.items() if c["verdict"] == ROBUST),
        "sections": "all" if sections is None else sorted(sections),
        **provenance.manifest(
            inputs={
                "e3": {"files": provenance.hash_files(e3_directory, [e3_directory / t / name for t in topologies for name in ("matrix.csv", "cells.csv")])},
                "cases": {"commit": provenance.git_commit(cases_root), "files": provenance.hash_files(cases_root, e2.input_files(cases_root, sections_root, topologies)[0])},
                "sections": {"commit": provenance.git_commit(sections_root), "files": provenance.hash_files(sections_root, e2.input_files(cases_root, sections_root, topologies)[1])},
            },
            config_snapshot=config_module.snapshot(dict(config)),
            extra={"basis": provenance.basis()},
        ),
    }
    if out is not None:
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        e4._write_rows(out / "sensitivity.csv", rows)
    return summary
