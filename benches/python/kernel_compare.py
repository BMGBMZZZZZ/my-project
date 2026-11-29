#!/usr/bin/env python3
"""Kernel-level comparison on identical inputs: pandapower, lightsim2grid, perunit.

pandapower solves a power flow in three stages: build the numeric problem
(Ybus, Sbus, bus types), call a Newton kernel, write results back to the tables.
This script times only the middle stage, and it feeds every kernel exactly the
arguments pandapower passes to its own::

    newtonpf(Ybus, Sbus, V0, ref, pv, pq, ...)

* ``pandapower``     pandapower's kernel (Python + numba, SciPy sparse solver)
* ``lightsim2grid``  ``lightsim2grid.newtonpf.newtonpf_new`` (C++, KLU)
* ``perunit``        ``perunit.newton_pf`` (Rust, faer)

Each call is "cold": the kernel receives a problem it has not seen before and
does its own structure analysis. That is the situation of one ``runpp`` call.
It is **not** a statement about end-to-end ``runpp`` time, nor about batch
studies, where lightsim2grid has dedicated classes that reuse work across
solves and perunit has nothing yet.

Usage::

    python benches/python/kernel_compare.py [--cases case118 ...] [--json out.json]
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import timeit
import warnings
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandapower as pp
import pandapower.networks as pn
import pandapower.pf.run_newton_raphson_pf as nr_module
import scipy

import perunit

try:
    import lightsim2grid
    from lightsim2grid.newtonpf import newtonpf_new as ls2g_newtonpf
except ImportError:  # pragma: no cover - optional baseline
    lightsim2grid = None
    ls2g_newtonpf = None

CASES = ["case9", "case14", "case30", "case118", "case300", "case1354pegase", "mv_oberrhein"]

RUNPP_OPTIONS = {
    "algorithm": "nr",
    "calculate_voltage_angles": True,
    "init": "dc",
    "tolerance_mva": 1e-8,
    "max_iteration": 10,
    "trafo_model": "t",
    "enforce_q_lims": False,
    "numba": True,
    "lightsim2grid": False,
}


def capture_kernel_call(name: str) -> dict[str, Any]:
    """Run pandapower once and keep the arguments of its kernel call."""
    net = getattr(pn, name)()
    captured: dict[str, Any] = {}
    original = nr_module.newtonpf

    def wrapper(Ybus, Sbus, V0, ref, pv, pq, ppci, options, *args):
        captured.update(
            Ybus=Ybus.copy(), Sbus=Sbus.copy(), V0=V0.copy(), ref=np.array(ref), pv=np.array(pv),
            pq=np.array(pq), ppci=ppci, options=dict(options), extra=args,
        )
        return original(Ybus, Sbus, V0, ref, pv, pq, ppci, options, *args)

    nr_module.newtonpf = wrapper
    try:
        pp.runpp(net, **RUNPP_OPTIONS)
    finally:
        nr_module.newtonpf = original
    captured["original"] = original
    return captured


def best_ms(fn: Callable[[], Any]) -> float:
    """Fastest time of one call in milliseconds (minimum over repeats)."""
    fn()  # warm up: numba compilation, lazy imports
    timer = timeit.Timer(fn)
    loops, elapsed = timer.autorange()
    loops = max(1, int(loops * 0.25 / max(elapsed, 1e-9)))
    return min(timer.repeat(repeat=7, number=loops)) / loops * 1e3


def deviation(v: np.ndarray, v_ref: np.ndarray) -> tuple[float, float]:
    vm = float(np.abs(np.abs(v) - np.abs(v_ref)).max())
    va = float(np.abs(np.degrees(np.angle(v / v_ref))).max())
    return vm, va


def run_case(name: str) -> dict[str, Any]:
    c = capture_kernel_call(name)
    tol, max_it = c["options"]["tolerance_mva"], c["options"]["max_iteration"]

    def run_pandapower():
        return c["original"](
            c["Ybus"], c["Sbus"], c["V0"].copy(), c["ref"], c["pv"], c["pq"], c["ppci"], c["options"], *c["extra"]
        )

    def run_perunit():
        return perunit.newton_pf(
            c["Ybus"], c["Sbus"], c["V0"], c["ref"], c["pv"], c["pq"], tolerance_pu=tol, max_iterations=max_it
        )

    v_ref, ok_ref, it_ref = run_pandapower()[:3]
    assert ok_ref, f"{name}: pandapower kernel did not converge"
    row: dict[str, Any] = {
        "case": name,
        "buses": int(c["Ybus"].shape[0]),
        "iterations": {"pandapower": int(it_ref)},
        "ms": {"pandapower": best_ms(run_pandapower)},
        "deviation": {},
    }

    result = run_perunit()
    assert result.converged, f"{name}: perunit did not converge"
    row["iterations"]["perunit"] = result.iterations
    row["ms"]["perunit"] = best_ms(run_perunit)
    row["deviation"]["perunit"] = deviation(result.v, v_ref)

    if ls2g_newtonpf is not None:
        ybus_csc = c["Ybus"].tocsc()

        def run_ls2g():
            return ls2g_newtonpf(ybus_csc, c["Sbus"], c["V0"].copy(), c["ref"], c["pv"], c["pq"], c["ppci"], c["options"])

        try:
            v, ok, iterations = run_ls2g()[:3]
            if not ok:
                raise RuntimeError("did not converge")
            row["iterations"]["lightsim2grid"] = int(iterations)
            row["ms"]["lightsim2grid"] = best_ms(run_ls2g)
            row["deviation"]["lightsim2grid"] = deviation(v, v_ref)
        except Exception as err:  # noqa: BLE001 - report, do not hide
            row["skipped"] = {"lightsim2grid": f"{type(err).__name__}: {err}"}
    return row


def cpu_model() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown CPU"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cases", nargs="+", choices=CASES, default=CASES)
    parser.add_argument("--json", type=Path, help="also write the raw numbers to this file")
    args = parser.parse_args()
    warnings.filterwarnings("ignore")

    environment = {
        "cpu": cpu_model(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "pandapower": pp.__version__,
        "lightsim2grid": getattr(lightsim2grid, "__version__", None),
        "perunit": perunit.__version__,
        "numpy": np.__version__,
        "scipy": scipy.__version__,
    }
    try:
        import numba

        environment["numba"] = numba.__version__
    except ImportError:
        environment["numba"] = None

    rows = [run_case(name) for name in args.cases]

    print("Kernel call on identical inputs, cold, single thread. Fastest of 7 repeats, milliseconds.\n")
    print("  ".join(f"{k}={v}" for k, v in environment.items()), "\n")
    print("| case | buses | steps | pandapower | lightsim2grid | perunit | perunit dVm (p.u.) | perunit dVa (deg) |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|")
    for row in rows:
        ms = row["ms"]
        ls2g = f"{ms['lightsim2grid']:.3f}" if "lightsim2grid" in ms else "n/a"
        steps = "/".join(str(row["iterations"].get(k, "-")) for k in ("pandapower", "lightsim2grid", "perunit"))
        vm, va = row["deviation"]["perunit"]
        print(
            f"| {row['case']} | {row['buses']} | {steps} | {ms['pandapower']:.3f} | {ls2g} "
            f"| {ms['perunit']:.3f} | {vm:.1e} | {va:.1e} |"
        )
    for row in rows:
        for who, why in row.get("skipped", {}).items():
            print(f"\n{row['case']}: {who} skipped: {why}")

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps({"environment": environment, "rows": rows}, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
