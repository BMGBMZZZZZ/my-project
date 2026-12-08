"""Cross-check: the matrices of E3 solved again by another program, held against the E3 run.

The study layer reaches its solver through :mod:`perunit_study.kernel` and
nowhere else, and a network is a pandapower network. With the backend
``pandapower`` every power flow is ``pandapower.runpp`` and every
short-circuit calculation ``pandapower.shortcircuit.calc_sc`` on the same
network with the same options; the control loops, the criteria and the
scan are those of E3. What is compared:

- ``matrix.csv``: the verdict of every cell and its binding criterion;
- ``cells.csv``: every recorded number, column by column;
- ``ik_max.csv``: the short-circuit scan.

This is a check of the solver under the study, not a second study: the
network data, the element models as pandapower's tables hold them and the
rules of the study layer are shared. Where perunit reads pandapower's
tables differently on purpose (``docs/reports/M2S.md``) the two differ, and
the differences are listed, not hidden.
"""

from __future__ import annotations

import csv
import json
import os
from collections import Counter
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import config as config_module
from . import e2, e3, provenance, sc, sc_factor
from .inputs import TOPOLOGIES
from .kernel import BACKEND_VARIABLE, BACKENDS

TOLERANCE = 1.5e-6  # numbers of cells.csv are written to six decimals
STATE = ("passed", "binding", "failed", "capacitors_in", "taps")  # what a cell is, apart from its numbers


def _rows(path: Path, key: Sequence[str]) -> dict[tuple, dict[str, str]]:
    with open(path, encoding="utf-8", newline="") as stream:
        return {tuple(row[k] for k in key): row for row in csv.DictReader(stream)}


def compare_tables(ours: Path, theirs: Path, key: Sequence[str], *, state: Sequence[str] = (), part: bool = False) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Two tables of the same layout: per column the rows that differ and the largest difference; and the differing entries.

    Numbers within :data:`TOLERANCE` are the same. A column whose name
    ends in ``detail`` is text made of numbers that are compared in their
    own columns; it is counted and not listed. With ``part`` the second
    table may hold some of the rows of the first only, and those are
    compared.
    """
    a, b = _rows(ours, key), _rows(theirs, key)
    if part and b.keys() <= a.keys():
        a = {where: a[where] for where in b}
    if a.keys() != b.keys():
        raise RuntimeError(f"{ours.name}: the two runs do not have the same rows")
    columns: dict[str, dict[str, Any]] = {}
    listed: list[dict[str, Any]] = []
    rows_differing = 0
    for where, mine in a.items():
        other, differs = b[where], False
        for name, x in mine.items():
            y = other[name]
            if x == y:
                continue
            try:
                gap: float | None = abs(float(x) - float(y))
            except ValueError:
                gap = None
            if gap is not None and gap <= TOLERANCE:
                continue
            entry = columns.setdefault(name, {"rows": 0, "largest_abs_difference": None, "at": ""})
            entry["rows"] += 1
            if gap is not None and (entry["largest_abs_difference"] is None or gap > entry["largest_abs_difference"]):
                entry.update({"largest_abs_difference": gap, "at": " ".join(where), "perunit": x, "other": y})
            if name.endswith("detail"):
                continue
            differs = True
            listed.append({**dict(zip(key, where)), "column": name, "perunit": x, "other": y, "abs_difference": "" if gap is None else f"{gap:.6f}"})
        rows_differing += differs
    return {
        "rows": len(a), "rows_differing": rows_differing, "columns_differing": dict(sorted(columns.items())),
        "rows_differing_in_state": {name: columns[name]["rows"] for name in state if name in columns},
    }, listed


def run(
    e3_directory: str | Path, cases_root: str | Path, sections_root: str | Path, out: str | Path, *, config: Mapping[str, Any],
    topologies: Sequence[str] = TOPOLOGIES, sections: Sequence[str] | None = None, processes: int = 1, backend: str = "pandapower", full: bool = False,
) -> dict[str, Any]:
    """Solve the matrices of the E3 run in ``e3_directory`` with ``backend`` and hold them against it.

    A case is solved once for the scenarios that share it unless ``full``
    (:func:`e2.make_judge`); the E3 run it is held against solved every
    cell on its own.
    """
    if backend not in BACKENDS or backend == "perunit":
        raise ValueError(f"a cross-check needs another solver than perunit: one of {[b for b in BACKENDS if b != 'perunit']}")
    e3_directory, out = Path(e3_directory), Path(out)
    sc_factor.factor_of_run(e3_directory, config)  # the E3 run is one of this configuration
    before = os.environ.get(BACKEND_VARIABLE)
    os.environ[BACKEND_VARIABLE] = backend  # read by every Kernel made from here on, in the worker processes too
    try:
        per_topology: dict[str, Any] = {}
        differences: list[dict[str, Any]] = []
        for t in topologies:
            controlled, _ = e3.evaluate(t, cases_root, sections_root, config, sections=sections, processes=processes, reuse=not full, with_baseline=False)
            scan_matrix, _ = e3.short_circuit_scan(t, cases_root, config)
            e2.write(controlled, out / t, config)
            sc.write(scan_matrix, out / t / "ik_max.csv")
            cells, listed = compare_tables(e3_directory / t / "cells.csv", out / t / "cells.csv", ("scenario", "mode"), state=STATE, part=sections is not None)
            scan, listed_scan = compare_tables(e3_directory / t / "ik_max.csv", out / t / "ik_max.csv", _scan_key(e3_directory / t / "ik_max.csv"))
            differences += [{"topology": t, "table": "cells", "scenario": r["scenario"], "mode": r["mode"], **{k: r[k] for k in ("column", "perunit", "other", "abs_difference")}} for r in listed]
            differences += [{"topology": t, "table": "ik_max", "scenario": " ".join(str(v) for k, v in r.items() if k not in ("column", "perunit", "other", "abs_difference")), "mode": "", **{k: r[k] for k in ("column", "perunit", "other", "abs_difference")}} for r in listed_scan]
            per_topology[t] = {
                # of a part of the sections the file is another one; the verdicts are compared in cells.csv either way
                "matrix_is_the_same_file": (out / t / "matrix.csv").read_bytes() == (e3_directory / t / "matrix.csv").read_bytes(),
                "cells": cells, "ik_max": scan,
                "cells_solved": len({id(c) for c in controlled.cells.values()}),
            }
    finally:
        if before is None:
            os.environ.pop(BACKEND_VARIABLE, None)
        else:
            os.environ[BACKEND_VARIABLE] = before
    by_column = Counter()
    for item in per_topology.values():
        for name, entry in item["cells"]["columns_differing"].items():
            by_column[name] += entry["rows"]
    case_files, section_files = e2.input_files(cases_root, sections_root, topologies)
    summary = {
        "study": f"cross-check of the E3 matrices: every power flow and short-circuit calculation by {backend} instead of perunit",
        "backend": backend,
        "tolerance": TOLERANCE,
        "matrices_are_the_same_files": all(item["matrix_is_the_same_file"] for item in per_topology.values()),
        "cells": sum(item["cells"]["rows"] for item in per_topology.values()),
        "cells_with_another_verdict": sum(item["cells"]["rows_differing_in_state"].get("passed", 0) for item in per_topology.values()),
        "cells_with_another_binding_criterion": sum(item["cells"]["rows_differing_in_state"].get("binding", 0) for item in per_topology.values()),
        "cells_with_other_capacitors_or_taps": sum(max(item["cells"]["rows_differing_in_state"].get(k, 0) for k in ("capacitors_in", "taps")) for item in per_topology.values()),
        "cells_differing_by_column": dict(sorted(by_column.items())),
        "topologies": per_topology,
        "sections": "all" if sections is None else sorted(sections),
        **provenance.manifest(
            inputs={
                "e3": {"files": provenance.hash_files(e3_directory, [e3_directory / t / name for t in topologies for name in ("matrix.csv", "cells.csv", "ik_max.csv")])},
                "cases": {"commit": provenance.git_commit(cases_root), "files": provenance.hash_files(cases_root, case_files)},
                "sections": {"commit": provenance.git_commit(sections_root), "files": provenance.hash_files(sections_root, section_files)},
            },
            config_snapshot=config_module.snapshot(dict(config)),
            extra={"basis": provenance.basis()},
        ),
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    columns = ["topology", "table", "scenario", "mode", "column", "perunit", "other", "abs_difference"]
    with open(out / "differences.csv", "w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(differences)
    return summary


def _scan_key(path: Path) -> tuple[str, ...]:
    with open(path, encoding="utf-8", newline="") as stream:
        head = next(csv.reader(stream))
    return tuple(head[:2])
