"""E1: the published TR4 sections, recomputed with perunit (framework 9.4).

Each of the 54 published sections is built by the cases' own script and
solved twice, by pandapower and by ``perunit.runpp``; the two are compared
bus by bus, and perunit is compared with the published bus voltages. An
element perunit does not model makes it refuse the network: such refusals
are collected and reported, never worked around.
"""

from __future__ import annotations

import copy
import csv
import importlib
import sys
from pathlib import Path
from typing import Any, Mapping

import numpy as np

from . import provenance
from .inputs import TOPOLOGIES, TOPOLOGY_DIR, read_json

DATA = Path("projects/tr4/data/phase2")
SOLVERS = Path("projects/tr4/solvers/tr4-phase2")
COMPARED = {
    "res_bus": ("vm_pu", "va_degree", "p_mw", "q_mvar"),
    "res_line": ("p_from_mw", "q_from_mvar", "p_to_mw", "q_to_mvar", "i_ka", "loading_percent"),
    "res_trafo": ("p_hv_mw", "q_hv_mvar", "p_lv_mw", "q_lv_mvar", "loading_percent"),
    "res_ext_grid": ("p_mw", "q_mvar"),
    "res_gen": ("p_mw", "q_mvar", "vm_pu"),
    "res_sgen": ("p_mw", "q_mvar"),
    "res_load": ("p_mw", "q_mvar"),
    "res_motor": ("p_mw", "q_mvar"),
    "res_shunt": ("p_mw", "q_mvar"),
}


def input_files(cases_root: str | Path) -> list[Path]:
    root = Path(cases_root)
    files = [root / DATA / "mapped_inputs/cases.json", root / DATA / "topology/tr4_network.json", root / DATA / "power_flow/buses_results.csv"]
    files += [root / SOLVERS / name for name in ("build_pandapower.py", "power_flow.py")]
    files += [root / TOPOLOGY_DIR / t / "network.json" for t in TOPOLOGIES]
    return files


def _cases_solver(cases_root: Path):
    """The ``solve`` of the cases' power_flow.py, which builds and runs pandapower."""
    import os

    os.environ.setdefault("NUMBA_DISABLE_JIT", "1")
    directory = str((cases_root / SOLVERS).resolve())
    sys.path.insert(0, directory)
    try:
        for name in ("build_pandapower", "power_flow"):
            sys.modules.pop(name, None)
        return importlib.import_module("power_flow").solve
    finally:
        sys.path.remove(directory)


def _adapt(scenario: Mapping[str, Any], model: Mapping[str, Any]) -> dict[str, Any]:
    """Drop the ties a topology has merged away (as the cases' check_topologies.py does)."""
    removed = set(model.get("topology_variant", {}).get("removed_switches", ()))
    out = copy.deepcopy(dict(scenario))
    out["switches"] = {k: v for k, v in out.get("switches", {}).items() if k not in removed}
    return out


def recompute(cases_root: str | Path, config: Mapping[str, Any], networks: tuple[str, ...] = ("mother", *TOPOLOGIES)) -> dict[str, Any]:
    """Recompute the published sections on each network and compare."""
    import perunit

    root = Path(cases_root)
    if not (root / DATA).is_dir():
        raise FileNotFoundError(f"{root / DATA} is missing: run `python -X utf8 projects/tr4/local_case.py unpack` in the cases checkout")
    solve = _cases_solver(root)
    cases = [c for c in read_json(root / DATA / "mapped_inputs/cases.json")["cases"] if c["availability"] == "READY_SCREENING"]
    with open(root / DATA / "power_flow/buses_results.csv", encoding="utf-8-sig", newline="") as stream:
        published = [r for r in csv.DictReader(stream) if r["vm_pu"] not in ("", None)]
    tol = config["e1"]

    report: dict[str, Any] = {"sections": len(cases), "networks": {}, "refused": [], "not_converged": []}
    for name in networks:
        path = root / DATA / "topology/tr4_network.json" if name == "mother" else root / TOPOLOGY_DIR / name / "network.json"
        model = read_json(path)
        merged = {old: new for new, olds in model.get("topology_variant", {}).get("merged_buses", {}).items() for old in olds}
        worst = {table: {col: 0.0 for col in cols} for table, cols in COMPARED.items()}
        worst_published, done, where = 0.0, 0, {"vm_pu": "", "va_degree": ""}
        perunit_vm: dict[tuple[str, str], float] = {}
        for case in cases:
            label = case["case_id"]
            reference = solve(model, _adapt(case["scenario"], model), keep_net=True)["net"]
            if not reference.converged:
                report["not_converged"].append({"network": name, "section": label, "solver": "pandapower"})
                continue
            net = copy.deepcopy(reference)
            try:
                perunit.runpp(net, negative_i0="pandapower", voltage_dependent_loads="pandapower")
            except perunit.NetworkError as error:  # an element perunit does not model
                report["refused"].append({"network": name, "section": label, "message": str(error)})
                continue
            except perunit.SolverError as error:
                report["not_converged"].append({"network": name, "section": label, "solver": "perunit", "message": str(error)})
                continue
            for table, cols in COMPARED.items():
                for col in cols:
                    a = reference[table][col].to_numpy(float)
                    b = net[table][col].to_numpy(float)
                    if not np.array_equal(np.isnan(a), np.isnan(b)):
                        raise AssertionError(f"{name}/{label}: {table}.{col} is NaN in different rows")
                    if a.size and not np.isnan(a).all():
                        d = np.nanmax(np.abs(a - b))
                        if d > worst[table][col]:
                            worst[table][col] = float(d)
                            if table == "res_bus" and col in where:
                                where[col] = f"{label}/{reference.bus.name.iat[int(np.nanargmax(np.abs(a - b)))]}"
            for bus, index in net.tr4_metadata["ac_bus_indices"].items():
                perunit_vm[label, bus] = float(net.res_bus.vm_pu.at[index])
            done += 1
        compared_published = 0
        for row in published:
            key = (row["case_id"], merged.get(row["id"], row["id"]))
            if key in perunit_vm:
                worst_published = max(worst_published, abs(float(row["vm_pu"]) - perunit_vm[key]))
                compared_published += 1
        vm, va = worst["res_bus"]["vm_pu"], worst["res_bus"]["va_degree"]
        report["networks"][name] = {
            "sections_compared": done,
            "max_abs_dvm_pu": vm,
            "max_abs_dvm_at": where["vm_pu"],
            "max_abs_dva_degree": va,
            "max_abs_dva_at": where["va_degree"],
            "max_abs_dvm_pu_vs_published": worst_published,
            "published_bus_values_compared": compared_published,
            "max_abs_difference": worst,
            "passed": done == len(cases) and vm <= tol["vm_tol_pu"] and va <= tol["va_tol_degree"] and worst_published <= tol["published_vm_tol_pu"],
        }
    report["passed"] = not report["refused"] and not report["not_converged"] and all(n["passed"] for n in report["networks"].values())
    report["tolerances"] = dict(tol)
    return report


def manifest(cases_root: str | Path, config_snapshot: Mapping[str, Any]) -> dict[str, Any]:
    root = Path(cases_root)
    return provenance.manifest(
        inputs={"cases": {"commit": provenance.git_commit(root), "files": provenance.hash_files(root, input_files(root))}},
        config_snapshot=config_snapshot,
    )
