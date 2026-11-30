#!/usr/bin/env python3
"""Generate pandapower reference data for conformance testing.

For every network in ``CASES`` this script writes four files into
``validation/reference/<case>/``:

``net.json``
    The network exactly as ``pandapower.to_json`` writes it. This is the input
    our importer has to understand.

``kernel.json``
    The numeric problem pandapower hands to its Newton kernel (Ybus, Sbus, V0,
    bus types) and the voltages the kernel returns. Captured by wrapping the
    kernel call, so it is what pandapower really solved, not a reconstruction.
    This is the reference for the *solve* layer and, through ``bus_lookup``, for
    the *compile* layer.

``results.json``
    Every non-empty ``res_*`` table after ``runpp``. This is the end-to-end
    reference.

``meta.json``
    Solver options, element counts and quality figures of the reference
    solution. Contains nothing machine-specific, so it is stable across hosts.

Usage::

    python validation/generate_reference.py            # (re)generate everything
    python validation/generate_reference.py --check    # compare against committed data
    python validation/generate_reference.py --cases case9 case14

See ``validation/README.md`` for the file formats.
"""

from __future__ import annotations

import argparse
import json
import math
import platform
import sys
import warnings
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandapower as pp
import pandapower.networks as pn
import pandapower.pf.run_newton_raphson_pf as nr_module
from pandapower.toolbox import clear_result_tables
import pandas as pd
import scipy
import scipy.sparse as sp

REFERENCE_FORMAT = 1

#: Networks to export: name -> zero-argument factory.
CASES: dict[str, Callable[[], Any]] = {
    "case9": pn.case9,
    "case14": pn.case14,
    "case30": pn.case30,
    "case118": pn.case118,
    "case300": pn.case300,
    "case1354pegase": pn.case1354pegase,
    "mv_oberrhein": pn.mv_oberrhein,
    "example_multivoltage": pn.example_multivoltage,
}

#: Every option is spelled out so a change of pandapower defaults cannot move
#: the reference silently.
#:
#: ``tolerance_mva``: despite its name, pandapower compares this number with the
#: infinity norm of the *per-unit* mismatch without dividing by the base power
#: (``pypower/newtonpf.py``: ``tol = options['tolerance_mva']``, checked in
#: pandapower 3.5.6). So this is 1e-10 p.u., two orders tighter than the
#: pandapower default, which keeps the reference far more accurate than the
#: conformance thresholds (1e-6 p.u., 1e-4 degree). It is not tighter still
#: because mv_oberrhein (1 MVA base, so injections of tens of p.u.) has a
#: round-off floor near 1e-11 p.u. and would converge only by luck. The mismatch
#: actually reached is recorded per case in ``meta.json``.
RUNPP_OPTIONS: dict[str, Any] = {
    "algorithm": "nr",
    "calculate_voltage_angles": True,
    "init": "dc",
    "max_iteration": 30,
    "tolerance_mva": 1e-10,
    "trafo_model": "t",
    "trafo_loading": "current",
    "enforce_p_lims": False,
    "enforce_q_lims": False,
    "check_connectivity": True,
    "voltage_depend_loads": True,
    "consider_line_temperature": False,
    "distributed_slack": False,
    "tdpf": False,
    "numba": False,
    "lightsim2grid": False,
}

#: Allowed drift in ``--check`` mode (p.u., degree, MW, Mvar, kA, percent).
CHECK_ATOL = 1e-8


class KernelTap:
    """Record what pandapower passes to, and gets back from, its Newton kernel."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._original = nr_module.newtonpf

    def __enter__(self) -> "KernelTap":
        original = self._original

        def wrapper(Ybus, Sbus, V0, ref, pv, pq, ppci, options, *args, **kwargs):
            record = {
                "Ybus": sp.csc_matrix(Ybus, copy=True),
                "Sbus": np.array(Sbus, dtype=complex, copy=True),
                "V0": np.array(V0, dtype=complex, copy=True),
                "ref": np.array(ref, dtype=np.int64, copy=True),
                "pv": np.array(pv, dtype=np.int64, copy=True),
                "pq": np.array(pq, dtype=np.int64, copy=True),
                "base_mva": float(ppci["baseMVA"]),
            }
            out = original(Ybus, Sbus, V0, ref, pv, pq, ppci, options, *args, **kwargs)
            record["V"] = np.array(out[0], dtype=complex, copy=True)
            record["success"] = bool(out[1])
            record["iterations"] = int(out[2])
            self.calls.append(record)
            return out

        nr_module.newtonpf = wrapper
        return self

    def __exit__(self, *exc: object) -> None:
        nr_module.newtonpf = self._original


def _complex(values: np.ndarray) -> dict[str, list[float]]:
    return {"re": [float(x) for x in values.real], "im": [float(x) for x in values.imag]}


def _cell(value: Any) -> Any:
    """Convert one DataFrame cell into something JSON can represent exactly."""
    if value is None:
        return None
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        value = float(value)
        return value if math.isfinite(value) else None
    return str(value)


def _table(frame: pd.DataFrame) -> dict[str, Any]:
    return {
        "columns": [str(c) for c in frame.columns],
        "index": [_cell(i) for i in frame.index],
        "data": [[_cell(v) for v in row] for row in frame.itertuples(index=False, name=None)],
    }


def build_reference(name: str) -> dict[str, Any]:
    """Run one case and return ``{"net.json": str, "kernel.json": dict, ...}``."""
    net = CASES[name]()
    # Some loaders run a power flow of their own before they return the network
    # (mv_oberrhein does). Results do not belong in an input file, and their
    # last digits depend on the environment, for instance on whether numba is
    # installed, which would make net.json differ from machine to machine.
    clear_result_tables(net)
    net_json = pp.to_json(net)

    zip_columns = [c for c in net.load.columns if c.startswith("const_")]
    if len(net.load) and zip_columns and float(net.load[zip_columns].abs().to_numpy().sum()) != 0.0:
        raise RuntimeError(
            f"{name}: voltage-dependent (ZIP) loads change Sbus inside the kernel; "
            "the captured Sbus would not describe the solved problem."
        )

    with KernelTap() as tap:
        pp.runpp(net, **RUNPP_OPTIONS)
    if not net.converged:
        raise RuntimeError(f"{name}: pandapower did not converge")
    if len(tap.calls) != 1:
        raise RuntimeError(f"{name}: expected exactly one kernel call, saw {len(tap.calls)}")
    call = tap.calls[0]

    ybus: sp.csc_matrix = call["Ybus"]
    ybus.sum_duplicates()
    ybus.sort_indices()
    n = ybus.shape[0]
    v = call["V"]
    ref, pv, pq = call["ref"], call["pv"], call["pq"]

    # Independent quality check of the reference: power mismatch at the solution.
    mismatch = v * np.conj(ybus @ v) - call["Sbus"]
    pvpq = np.concatenate([pv, pq])
    f = np.concatenate([mismatch[pvpq].real, mismatch[pq].imag])
    mismatch_inf = float(np.abs(f).max()) if f.size else 0.0

    # pandapower bus index -> row of the kernel problem.
    lookup = np.asarray(net._pd2ppc_lookups["bus"], dtype=np.int64)
    bus_index = net.bus.index.to_numpy(dtype=np.int64)
    bus_lookup = lookup[bus_index]
    solved = bus_lookup < n
    vm_err = np.abs(np.abs(v[bus_lookup[solved]]) - net.res_bus.vm_pu.to_numpy()[solved])
    va_err = np.abs(
        np.degrees(np.angle(v[bus_lookup[solved]])) - net.res_bus.va_degree.to_numpy()[solved]
    )
    if vm_err.max() > 1e-12 or va_err.max() > 1e-9:
        raise RuntimeError(f"{name}: bus lookup does not reproduce res_bus")

    kernel = {
        "reference_format": REFERENCE_FORMAT,
        "base_mva": call["base_mva"],
        "n_bus": int(n),
        "ybus": {
            "format": "csc",
            "indptr": [int(x) for x in ybus.indptr],
            "indices": [int(x) for x in ybus.indices],
            **_complex(ybus.data),
        },
        "sbus": _complex(call["Sbus"]),
        "v0": _complex(call["V0"]),
        "ref": [int(x) for x in ref],
        "pv": [int(x) for x in pv],
        "pq": [int(x) for x in pq],
        "v": _complex(v),
        "iterations": call["iterations"],
        "bus_index": [int(x) for x in bus_index],
        "bus_lookup": [int(x) for x in bus_lookup],
    }

    results = {
        "reference_format": REFERENCE_FORMAT,
        "tables": {
            key: _table(net[key])
            for key in sorted(net.keys())
            if key.startswith("res_") and isinstance(net[key], pd.DataFrame) and len(net[key])
        },
    }

    element_tables = [
        key
        for key in sorted(net.keys())
        if isinstance(net[key], pd.DataFrame)
        and len(net[key])
        and not key.startswith(("res_", "_"))
        and key not in ("poly_cost", "pwl_cost", "measurement", "group", "controller")
    ]
    meta = {
        "reference_format": REFERENCE_FORMAT,
        "case": name,
        "source": f"pandapower.networks.{CASES[name].__name__}()",
        "pandapower_version": pp.__version__,
        "pandapower_format_version": str(net.format_version),
        "sn_mva": float(net.sn_mva),
        "f_hz": float(net.f_hz),
        "runpp_options": RUNPP_OPTIONS,
        "elements": {key: int(len(net[key])) for key in element_tables},
        "kernel": {
            "n_bus": int(n),
            "n_ref": int(len(ref)),
            "n_pv": int(len(pv)),
            "n_pq": int(len(pq)),
            "ybus_nnz": int(ybus.nnz),
            "iterations": call["iterations"],
            "mismatch_inf_pu": mismatch_inf,
        },
    }
    return {"net.json": net_json, "kernel.json": kernel, "results.json": results, "meta.json": meta}


def _dump(obj: Any, pretty: bool) -> str:
    if pretty:
        return json.dumps(obj, indent=2, allow_nan=False) + "\n"
    return json.dumps(obj, separators=(",", ":"), allow_nan=False) + "\n"


def write_reference(out_dir: Path, name: str, ref: dict[str, Any]) -> None:
    case_dir = out_dir / name
    case_dir.mkdir(parents=True, exist_ok=True)
    (case_dir / "net.json").write_text(ref["net.json"], encoding="utf-8")
    (case_dir / "kernel.json").write_text(_dump(ref["kernel.json"], pretty=False), encoding="utf-8")
    (case_dir / "results.json").write_text(_dump(ref["results.json"], pretty=False), encoding="utf-8")
    (case_dir / "meta.json").write_text(_dump(ref["meta.json"], pretty=True), encoding="utf-8")


def _max_table_drift(new: dict[str, Any], old: dict[str, Any]) -> tuple[float, list[str]]:
    """Largest absolute difference over all numeric cells, plus structural problems."""
    problems: list[str] = []
    worst = 0.0
    if sorted(new) != sorted(old):
        problems.append(f"table set differs: {sorted(set(new) ^ set(old))}")
    for key in sorted(set(new) & set(old)):
        a, b = new[key], old[key]
        if a["columns"] != b["columns"] or a["index"] != b["index"]:
            problems.append(f"{key}: columns or index differ")
            continue
        for row_a, row_b in zip(a["data"], b["data"]):
            for x, y in zip(row_a, row_b):
                if isinstance(x, float) and isinstance(y, float):
                    worst = max(worst, abs(x - y))
                elif x != y:
                    problems.append(f"{key}: non-numeric cell differs ({x!r} vs {y!r})")
    return worst, problems


def _net_json_difference(old: str, new: str) -> str:
    """Names the top-level entries in which two pandapower JSON documents differ."""
    try:
        a, b = json.loads(old)["_object"], json.loads(new)["_object"]
    except (ValueError, KeyError, TypeError):
        return "the files are not comparable as pandapower JSON"
    keys = sorted(key for key in set(a) | set(b) if a.get(key) != b.get(key))
    shown = ", ".join(keys[:12]) + (", ..." if len(keys) > 12 else "")
    return f"differs in: {shown}" if keys else "differs only in formatting"


def _complex_drift(old: dict[str, Any], new: dict[str, Any]) -> tuple[float, float]:
    """Largest absolute difference of two {"re": [...], "im": [...]} arrays, and their scale."""
    drift = scale = 0.0
    for part in ("re", "im"):
        a, b = np.array(old[part], dtype=float), np.array(new[part], dtype=float)
        if a.shape != b.shape:
            return math.inf, 1.0
        if a.size:
            drift = max(drift, float(np.abs(a - b).max()))
            scale = max(scale, float(np.abs(a).max()))
    return drift, scale


def check_reference(out_dir: Path, name: str, ref: dict[str, Any]) -> list[str]:
    """Compare a freshly generated reference with the committed one.

    Reports everything that differs, not just the first thing: the structure of
    the numeric problem exactly, its numbers and the result tables within
    ``CHECK_ATOL`` (relative to the largest magnitude for quantities above 1).
    ``meta.json`` is informational and not compared.
    """
    case_dir = out_dir / name
    problems: list[str] = []
    try:
        old_net = (case_dir / "net.json").read_text(encoding="utf-8")
        old_kernel = json.loads((case_dir / "kernel.json").read_text(encoding="utf-8"))
        old_results = json.loads((case_dir / "results.json").read_text(encoding="utf-8"))
    except FileNotFoundError as err:
        return [f"missing file: {err.filename}"]

    if old_net != ref["net.json"]:
        problems.append(f"net.json {_net_json_difference(old_net, ref['net.json'])}")

    new_kernel = ref["kernel.json"]
    structure_matches = True
    for key in ("n_bus", "ref", "pv", "pq", "bus_index", "bus_lookup", "iterations"):
        if old_kernel[key] != new_kernel[key]:
            problems.append(f"kernel.json: {key} differs")
            structure_matches = structure_matches and key == "iterations"
    for key in ("indptr", "indices"):
        if old_kernel["ybus"][key] != new_kernel["ybus"][key]:
            problems.append(f"kernel.json: ybus.{key} differs")
            structure_matches = False
    if structure_matches:
        for key in ("ybus", "sbus", "v0", "v"):
            drift, scale = _complex_drift(old_kernel[key], new_kernel[key])
            if drift > CHECK_ATOL * max(1.0, scale):
                problems.append(f"kernel.json: {key} drifted by {drift:.3e} (largest magnitude {scale:.3e})")

    drift, table_problems = _max_table_drift(ref["results.json"]["tables"], old_results["tables"])
    problems.extend(table_problems)
    if drift > CHECK_ATOL:
        problems.append(f"results.json: numeric drift {drift:.3e} > {CHECK_ATOL:.0e}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=Path(__file__).parent / "reference")
    parser.add_argument("--cases", nargs="+", choices=sorted(CASES), default=list(CASES))
    parser.add_argument(
        "--check",
        action="store_true",
        help="do not write; fail if regenerated data differs from the committed reference",
    )
    args = parser.parse_args()
    warnings.filterwarnings("ignore")

    failures = 0
    summary = []
    for name in args.cases:
        ref = build_reference(name)
        k = ref["meta.json"]["kernel"]
        line = (
            f"{name:16s} buses={k['n_bus']:5d} (ref {k['n_ref']}, pv {k['n_pv']}, pq {k['n_pq']})"
            f"  nnz(Ybus)={k['ybus_nnz']:5d}  iterations={k['iterations']}"
            f"  mismatch={k['mismatch_inf_pu']:.1e} p.u."
        )
        if args.check:
            problems = check_reference(args.out, name, ref)
            print(line, "OK" if not problems else "DRIFT")
            for problem in problems:
                print("    -", problem)
            failures += bool(problems)
        else:
            write_reference(args.out, name, ref)
            print(line)
        summary.append(ref["meta.json"])

    if args.check:
        return 1 if failures else 0

    if set(args.cases) == set(CASES):
        index = {
            "reference_format": REFERENCE_FORMAT,
            "cases": list(CASES),
            "generated_with": {
                "pandapower": pp.__version__,
                "numpy": np.__version__,
                "scipy": scipy.__version__,
                "pandas": pd.__version__,
                "python": platform.python_version(),
            },
        }
        (args.out / "index.json").write_text(_dump(index, pretty=True), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
