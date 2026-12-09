"""How the ranking holds as the converter contribution to Ik max is taken down (framework 11, no. 14).

The Ik max scan adds ``k`` times the rated current of every converter to
the current of the voltage sources as magnitudes, which is an upper bound
of the phasor sum. This scan multiplies that contribution by a factor
(``sensitivity.converter_contribution_factors``), repeats the Ik max scan
and the cover of E4 for each factor, and reports where the order of the
topologies changes. The factor is a sensitivity parameter, not a model of
the converters: the conclusions of the study stay those of factor 1.0.

Only the short-circuit criterion depends on the factor; the power flows and
the controls do not. A matrix of E3 is therefore judged again from its
``cells.csv``, not solved again: every cell keeps the verdicts it has and
takes the short-circuit verdict of the new scan. At the factor of the E3
run this gives back the bytes of its ``matrix.csv``, which is checked on
every run. This is one item of stage E5, done ahead of the rest.
"""

from __future__ import annotations

import copy
import csv
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import config as config_module
from . import criteria, e2, e3, e4, provenance, sc
from .inputs import TOPOLOGIES, TOPOLOGY_DIR, read_json, read_network
from .matrix import Verdict, cell_from_verdicts
from .model import NetworkModel

META = 6  # columns of matrix.csv before the modes
NOT_SCANNED = ("sensitivity", "voltage_stability", "reuse", "version", "description")  # parts of the configuration no result of E3 depends on


def with_factor(config: Mapping[str, Any], factor: float) -> dict[str, Any]:
    """The same configuration with the converter contribution multiplied by ``factor``."""
    body = copy.deepcopy(dict(config))
    body["converter_short_circuit"]["contribution_factor"] = float(factor)
    return config_module.check(body)


def label(factor: float) -> str:
    """The directory of a factor: ``factor_0.900``."""
    return f"factor_{factor:.3f}"


def _comparable(values: Mapping[str, Any]) -> dict[str, Any]:
    """A configuration without what this scan varies."""
    body = copy.deepcopy(dict(values))
    for section in NOT_SCANNED:
        body.pop(section, None)
    if not body.get("droop", {}).get("enabled"):
        body.pop("droop", None)  # off, or a run from before the droop power flow existed: the same results
    body["converter_short_circuit"] = {k: v for k, v in body["converter_short_circuit"].items() if not k.startswith("contribution_factor")}
    return body


def factor_of_run(e3_directory: str | Path, config: Mapping[str, Any]) -> float:
    """The factor an E3 run was made with; refuses a run whose configuration differs in anything else.

    A run from before the factor existed has no such key: it added the
    contributions in full, which is factor 1.0.
    """
    stored = json.loads((Path(e3_directory) / "summary.json").read_text(encoding="utf-8"))["config"]["values"]
    if _comparable(stored) != _comparable(config):
        raise config_module.ConfigError(f"the E3 run in {e3_directory} was made with another configuration than the one given")
    return float(stored["converter_short_circuit"].get("contribution_factor", 1.0))


def rejudge(
    e3_directory: str | Path, out_directory: str | Path, network: NetworkModel,
    found: Mapping[tuple[str, str], sc.ShortCircuit], config: Mapping[str, Any],
) -> dict[str, int]:
    """Write the matrix of one topology again with the short-circuit verdicts of ``found``.

    Reads ``matrix.csv`` and ``cells.csv`` of the E3 run, writes
    ``matrix.csv`` in the same layout, and returns the counts.
    """
    names = [c.__name__ for c in criteria.E3_CRITERIA]
    cells: dict[tuple[str, str], dict[str, str]] = {}
    with open(Path(e3_directory) / "cells.csv", encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            cells[(row["scenario"], row["mode"])] = row
    counts = {"cells": 0, "cells_passed": 0, "cells_failing_short_circuit": 0, "cells_failing_short_circuit_only": 0, "cells_failing_peak_current": 0, "scenarios": 0, "scenarios_covered": 0}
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
                    if name == "short_circuit":
                        verdicts.append(sc.verdict(network, found[(mode, line[event_at])], config))
                    elif name == "peak_current":
                        verdicts.append(sc.peak_verdict(network, found[(mode, line[event_at])], config))
                    else:
                        margin = row[f"{name}_margin"]
                        verdicts.append(Verdict(name, name not in failed, float(margin) if margin else None))
                cell = cell_from_verdicts(verdicts, config["binding_order"])
                texts.append(e2.cell_text(cell))
                covered = covered or cell.passed
                counts["cells"] += 1
                counts["cells_passed"] += cell.passed
                counts["cells_failing_short_circuit"] += "short_circuit" in cell.failed
                counts["cells_failing_short_circuit_only"] += cell.failed == ("short_circuit",)
                counts["cells_failing_peak_current"] += "peak_current" in cell.failed
            counts["scenarios"] += 1
            counts["scenarios_covered"] += covered
            out.writerow([*line[:META - 1], int(covered), *texts])
    return counts


def crossing(factors: Sequence[float], margins: Sequence[float | None]) -> tuple[float | None, str]:
    """Where a short-circuit margin crosses zero between the factors scanned, by linear interpolation.

    The current is the sum of a part that does not depend on the factor and
    a part in proportion to it, so between two factors the margin of a bus
    is a straight line; the envelope over the generators and over the buses
    makes it piecewise so, and the interpolation an estimate.
    """
    pairs = sorted((f, m) for f, m in zip(factors, margins) if m is not None)
    if not pairs or all(m >= 0.0 for _, m in pairs):
        return None, "within the rating at every factor"
    if all(m < 0.0 for _, m in pairs):
        return None, f"over the rating at every factor, down to {pairs[0][0]:g}"
    for (f_low, m_low), (f_high, m_high) in zip(pairs, pairs[1:]):
        if m_low >= 0.0 > m_high:
            return f_low + (f_high - f_low) * m_low / (m_low - m_high), f"within the rating at {f_low:g}, over it at {f_high:g}"
    return None, "not monotonic"


def run(
    e3_directory: str | Path, cases_root: str | Path, sections_root: str | Path, out: str | Path, *,
    config: Mapping[str, Any] | None = None, topologies: Sequence[str] = TOPOLOGIES,
) -> dict[str, Any]:
    """The Ik max scan, the matrices and the cover of E4 for every factor; write under ``out``, return the summary."""
    config = config_module.load() if config is None else config
    e3_directory, out = Path(e3_directory), Path(out)
    factors = [float(f) for f in config["sensitivity"]["converter_contribution_factors"]]
    base_factor = factor_of_run(e3_directory, config)
    networks = {t: NetworkModel(read_network(Path(cases_root) / TOPOLOGY_DIR / t / "network.json", config), config) for t in topologies}
    by_factor: dict[str, Any] = {}
    scans: dict[float, dict[str, Any]] = {}
    for factor in factors:
        cfg = with_factor(config, factor)
        directory = out / label(factor)
        per_topology: dict[str, Any] = {}
        scans[factor] = {}
        for t in topologies:
            scan_matrix, found = e3.short_circuit_scan(t, cases_root, cfg)
            scans[factor][t] = scan_matrix
            sc.write(scan_matrix, directory / "e3" / t / "ik_max.csv")
            counts = rejudge(e3_directory / t, directory / "e3" / t, networks[t], found, cfg)
            if factor == base_factor and (directory / "e3" / t / "matrix.csv").read_bytes() != (e3_directory / t / "matrix.csv").read_bytes():
                raise RuntimeError(f"{t}: judged again at the factor of the E3 run ({factor:g}), the matrix is not the one E3 wrote")
            per_topology[t] = {**counts, "short_circuit_scan": e3.short_circuit_statistics(scan_matrix)}
        cover = e4.run(directory / "e3", cases_root, sections_root, directory / "e4", config=cfg, topologies=topologies, with_motor_start=False)
        for t in topologies:
            result = cover["topologies"][t]
            per_topology[t].update({
                "modes": [m["mode"] for m in result["modes"]],
                **{k: result[k] for k in ("base_modes", "mode_count", "switch_count", "margin", "coverage_bus_fault", "coverage_other", "coverage_by_class", "weighted_exposure_h", "uncovered_scenarios", "optimal_sets_of_this_size")},
            })
        by_factor[label(factor)] = {
            "factor": factor, "ranking": cover["ranking"], "order": " > ".join(r["topology"] for r in cover["ranking"]),
            "order_and_levels": "".join(f" >[{r['separated_from_previous_by']}] {r['topology']}" if r["rank"] > 1 else r["topology"] for r in cover["ranking"]),
            "topologies": per_topology, "matrix_sha256": cover["inputs"]["e3"]["files"],
        }
    rows = thresholds(factors, scans, topologies)
    descending = sorted(factors, reverse=True)
    # a change is a change of the order or of the level that separates a place from the one before it
    changes = [
        {"from_factor": a, "to_factor": b, "ranking_from": by_factor[label(a)]["order_and_levels"], "ranking_to": by_factor[label(b)]["order_and_levels"]}
        for a, b in zip(descending, descending[1:]) if by_factor[label(a)]["order_and_levels"] != by_factor[label(b)]["order_and_levels"]
    ]
    summary = {
        "study": "ranking against the converter contribution factor in the Ik max scan (sensitivity; conclusions stay those of factor 1.0)",
        "factors": factors,
        "factor_of_the_e3_run": base_factor,
        "by_factor": by_factor,
        "ranking_changes_between": changes,
        "mode_event_pairs_over_the_rating_at_some_factor": len(rows),
        **provenance.manifest(
            inputs={
                "e3": {"files": provenance.hash_files(e3_directory, [e3_directory / t / name for t in topologies for name in ("matrix.csv", "cells.csv")])},
                "cases": {"commit": provenance.git_commit(cases_root), "files": provenance.hash_files(cases_root, e2.input_files(cases_root, sections_root, topologies)[0])},
                "sections": {"commit": provenance.git_commit(sections_root)},
            },
            config_snapshot=config_module.snapshot(dict(config)),
        ),
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    e4._write_rows(out / "ranking.csv", [{"factor": by_factor[label(f)]["factor"], **r, "modes": ";".join(by_factor[label(f)]["topologies"][r["topology"]]["modes"])} for f in factors for r in by_factor[label(f)]["ranking"]])
    e4._write_rows(out / "thresholds.csv", rows)
    return summary


def thresholds(factors: Sequence[float], scans: Mapping[float, Mapping[str, Any]], topologies: Sequence[str]) -> list[dict[str, Any]]:
    """Every (mode, event) that is over the rating at some factor: its margin at each factor and where it crosses."""
    rows = []
    for t in topologies:
        first = scans[factors[0]][t]
        for event in first.rows:
            for mode in first.columns:
                cells = [scans[f][t].cell(event, mode) for f in factors]
                if not any({"short_circuit", "peak_current"} & set(c.failed) for c in cells):
                    continue
                margins = [next(v.margin for v in c.verdicts if v.criterion == "short_circuit") for c in cells]
                at, note = crossing(factors, margins)
                rows.append({
                    "topology": t, "event": event.id, "mode": mode.id, "pcc": mode.pcc, "worst_bus": cells[0].record["worst_bus"],
                    **{f"ik_max_10kv_ka_at_{f:g}": c.record["ik_max_10kv_ka"] for f, c in zip(factors, cells)},
                    **{f"passed_at_{f:g}": int("short_circuit" not in c.failed) for f, c in zip(factors, cells)},
                    **{f"peak_passed_at_{f:g}": int("peak_current" not in c.failed) for f, c in zip(factors, cells)},
                    "factor_at_the_rating": "" if at is None else f"{at:.4f}", "note": note,
                })
    return rows
