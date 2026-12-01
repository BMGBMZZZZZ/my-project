"""Evaluation of the differentiable power-flow prototype.

    python evaluate.py gradients   # adjoint gradients against finite differences of pandapower.runpp
    python evaluate.py cost        # what a gradient costs, against finite differences and against unrolling
    python evaluate.py all

Writes results/*.json and results/*.md. Run in the project's virtualenv
(pandapower 3.5.6, jax, perunit installed by `cargo xtask python`).
"""

from __future__ import annotations

import copy
import json
import statistics
import sys
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

import jax  # noqa: E402
import jax.numpy as jnp  # noqa: E402
import numpy as np  # noqa: E402
import pandapower as pp  # noqa: E402
import pandapower.networks as pn  # noqa: E402

import pudiff  # noqa: E402

RESULTS = Path(__file__).parent / "results"
CASES = ["case9", "case14", "case30", "case118", "case300", "case1354pegase"]
SAMPLES_PER_COLUMN = 6
SEED = 20261130
STEP = 1e-4
RELIABLE = 1e-3


def outputs(net):
    """Three scalars of different kinds, the same for both tools: total
    losses, the voltage of the bus that is lowest in the base case, the
    loading of the line that is highest in the base case."""
    base = copy.deepcopy(net)
    pp.runpp(base, tolerance_mva=1e-10)
    model = pudiff.from_pandapower(net)
    pq = model.structure.pq
    low_bus = int(pq[np.argmin(base.res_bus.vm_pu.to_numpy()[pq])])
    loading = base.res_line.loading_percent.to_numpy()
    in_service = np.flatnonzero(net.line.in_service.to_numpy())
    rated = [k for k in range(len(in_service)) if np.isfinite(loading[in_service[k]])]
    hot = max(rated, key=lambda k: loading[in_service[k]]) if rated else None

    def ours(params):
        vm, va = model.solve(params)
        res = model.results(params, vm, va)
        values = [res["losses_mw"], vm[low_bus]]
        if hot is not None:
            values.append(res["line"]["loading_percent"][hot])
        return jnp.stack(values)

    def theirs(changed):
        pp.runpp(changed, tolerance_mva=1e-11, max_iteration=30)
        values = [changed.res_line.pl_mw.sum() + changed.res_trafo.pl_mw.sum(), changed.res_bus.vm_pu.iloc[low_bus]]
        if hot is not None:
            values.append(changed.res_line.loading_percent.iloc[in_service[hot]])
        return np.array(values)

    names = ["losses_mw", f"vm_pu of bus {model.bus_index[low_bus]}"]
    if hot is not None:
        names.append(f"loading_percent of line {model.index['line'][hot]}")
    return model, ours, theirs, names


def gradients():
    rng = np.random.default_rng(SEED)
    rows, summary = [], {}
    for case in CASES:
        net = getattr(pn, case)()
        model, ours, theirs, names = outputs(net)
        jacobian = jax.jacrev(ours)(model.params)  # one adjoint solve per output
        for table, columns in pudiff.COLUMNS.items():
            count = len(model.index[table])
            if count == 0:
                continue
            for column in columns:
                picks = rng.choice(count, size=min(count, SAMPLES_PER_COLUMN), replace=False)
                for k in picks:
                    label = model.index[table][k]
                    x = float(net[table].at[label, column]) if column in net[table].columns else np.nan
                    if not np.isfinite(x):
                        continue  # a value that is not given has no neighbourhood in pandapower
                    # Central differences at two step sizes. Where the two do
                    # not agree, the finite difference is no reference: the
                    # step is too large for the curvature or too small for the
                    # tolerance of the solver.
                    estimates = []
                    for h in (STEP * (abs(x) or 1.0), STEP / 10 * (abs(x) or 1.0)):
                        sides = []
                        for sign in (+1, -1):
                            changed = copy.deepcopy(net)
                            changed[table][column] = changed[table][column].astype(float)
                            changed[table].at[label, column] = x + sign * h
                            sides.append(theirs(changed))
                        estimates.append((sides[0] - sides[1]) / (2 * h))
                    fd, spread = estimates[0], np.abs(estimates[0] - estimates[1])
                    adjoint = np.asarray(jacobian[table][column])[:, k]
                    for o, name in enumerate(names):
                        scale = max(abs(fd[o]), abs(adjoint[o]))
                        rows.append({
                            "case": case, "table": table, "column": column, "index": int(label), "output": name.split(" ")[0],
                            "adjoint": float(adjoint[o]), "finite_difference": float(fd[o]),
                            "finite_difference_spread": float(spread[o]),
                            "error": float(abs(adjoint[o] - fd[o])), "scale": float(scale),
                        })
        print(case, len(rows), flush=True)
    # A comparison counts where the finite difference is a reference: its two
    # step sizes agree to RELIABLE of the gradient. The others are counted
    # and compared in absolute terms.
    for row in rows:
        reliable = row["scale"] > 0 and row["finite_difference_spread"] <= RELIABLE * row["scale"]
        row["relative_error"] = row["error"] / row["scale"] if reliable else None
    by_column = {}
    for row in rows:
        by_column.setdefault((row["table"], row["column"]), []).append(row)
    lines = [
        "| table | column | comparisons | with a reliable finite difference | largest relative error | median | "
        "others: largest absolute difference | others: largest spread of the finite difference itself |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    worst = 0.0
    for (table, column), group in by_column.items():
        rel = [r["relative_error"] for r in group if r["relative_error"] is not None]
        other = [r for r in group if r["relative_error"] is None]
        worst = max([worst] + rel)
        cells = [table, column, str(len(group)), str(len(rel))]
        cells += [f"{max(rel):.1e}", f"{statistics.median(rel):.1e}"] if rel else ["", ""]
        cells += [f"{max(r['error'] for r in other):.1e}", f"{max(r['finite_difference_spread'] for r in other):.1e}"] if other else ["", ""]
        lines.append("| " + " | ".join(cells) + " |")
    reliable_rows = [r for r in rows if r["relative_error"] is not None]
    summary = {
        "comparisons": len(rows),
        "reliable": len(reliable_rows),
        "largest_relative_error": worst,
        "within_1e-4": sum(r["relative_error"] <= 1e-4 for r in reliable_rows),
        "largest_relative_error_where_gradient_above_1e-3": max(
            (r["relative_error"] for r in reliable_rows if r["scale"] >= 1e-3), default=0.0),
        "reliable_where_gradient_above_1e-3": sum(r["scale"] >= 1e-3 for r in reliable_rows),
        "within_1e-6": sum(r["relative_error"] <= 1e-6 for r in reliable_rows),
        "others_largest_absolute_difference": max((r["error"] for r in rows if r["relative_error"] is None), default=0.0),
        "cases": CASES, "samples_per_column": SAMPLES_PER_COLUMN, "seed": SEED, "step": STEP, "reliable_if": RELIABLE,
    }
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "gradients.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=1))
    (RESULTS / "gradients.md").write_text(
        "# Adjoint gradients against central finite differences of `pandapower.runpp`\n\n"
        f"{len(rows)} comparisons on {', '.join(CASES)}: up to {SAMPLES_PER_COLUMN} elements per column, three outputs each "
        "(total losses, the lowest PQ-bus voltage, the highest line loading). pandapower at `tolerance_mva=1e-11`. "
        f"Central differences at two steps, {STEP:g} and {STEP / 10:g} of the value (of 1 for a value of 0). "
        f"A finite difference counts as reliable if the two agree to {RELIABLE:g} of the gradient; "
        "relative error is the difference over the larger of the two gradients.\n\n" + "\n".join(lines) + "\n\n"
        f"Of {len(rows)} comparisons, {len(reliable_rows)} have a reliable finite difference. Of these, "
        f"{summary['within_1e-6']} agree to 1e-6, {summary['within_1e-4']} to 1e-4; the largest relative error is {worst:.1e}. "
f"Among the {summary['reliable_where_gradient_above_1e-3']} of them whose gradient is at least 1e-3 in the units of "
        f"the output per unit of the column, the largest relative error is "
        f"{summary['largest_relative_error_where_gradient_above_1e-3']:.1e}; the larger errors belong to gradients so small "
        "that the finite difference has few significant digits left. "
                "Where the finite difference is not reliable (mostly gradients that are zero or nearly so, such as those with "
        "respect to the angle of the reference), the two differ by at most "
        f"{summary['others_largest_absolute_difference']:.1e} in absolute terms.\n"
    )
    print(json.dumps(summary, indent=1))


def median_time(call, runs=7):
    call()
    times = []
    for _ in range(runs):
        t = time.perf_counter()
        call()
        times.append(time.perf_counter() - t)
    return statistics.median(times) * 1e3


def unrolled(model):
    """What one writes without an implicit derivative: Newton steps in JAX,
    dense, with automatic differentiation through every step."""
    s = model.structure
    a, pq, n = s.angle_unknowns, s.pq, s.n
    rows, cols = jnp.asarray(s.rows), jnp.asarray(s.cols)

    def mismatch(x, y, sched, vm_set, va_ref):
        va = va_ref.at[a].set(x[: len(a)])
        vm = vm_set.at[pq].set(x[len(a):])
        v = vm * jnp.exp(1j * va)
        calc = v * jnp.conj(y @ v)
        return jnp.concatenate([(calc - sched).real[a], (calc - sched).imag[pq]])

    def solve(params, steps=8):
        g, b, p, q, vm_set, va_ref = model.assemble(params)
        y = jnp.zeros((n, n), dtype=complex).at[rows, cols].add(g + 1j * b)
        sched = p + 1j * q
        x = jnp.concatenate([jnp.zeros(len(a)), jnp.ones(len(pq))])
        for _ in range(steps):
            f = mismatch(x, y, sched, vm_set, va_ref)
            x = x - jnp.linalg.solve(jax.jacfwd(mismatch)(x, y, sched, vm_set, va_ref), f)
        return vm_set.at[pq].set(x[len(a):]), va_ref.at[a].set(x[: len(a)])

    return solve


def cost():
    rows = []
    for case in CASES:
        net = getattr(pn, case)()
        model = pudiff.from_pandapower(net, start="flat")  # every solve from scratch
        n_params = sum(int(np.size(v)) for t in model.params.values() for v in t.values())

        def losses(params, solve=model.solve):
            vm, va = solve(params)
            return model.results(params, vm, va)["losses_mw"]

        value = jax.jit(losses)
        gradient = jax.jit(jax.grad(losses))
        t_value = median_time(lambda: value(model.params).block_until_ready())
        t_grad = median_time(lambda: jax.tree_util.tree_map(lambda x: x.block_until_ready(), gradient(model.params)))
        work = copy.deepcopy(net)
        t_pandapower = median_time(lambda: pp.runpp(work))
        # Where the time of a gradient goes, outside JAX.
        given = [np.asarray(x) for x in model.assemble(model.params)]
        t_kernel = median_time(lambda: pudiff.solve(model.structure, *given))
        solution = pudiff.solve(model.structure, *given)
        ones = np.ones(model.structure.n)

        def pull_back(keep_factors):
            if not keep_factors:
                solution._lu = None
            pudiff.vjp(model.structure, given[0], given[1], solution, ones, ones)

        t_vjp = median_time(lambda: pull_back(False))
        t_vjp_factors = median_time(lambda: pull_back(True))
        row = {"case": case, "buses": len(net.bus), "parameters": n_params, "value_ms": t_value, "gradient_ms": t_grad,
               "pandapower_runpp_ms": t_pandapower, "finite_differences_s": 2 * n_params * t_pandapower / 1e3,
               "kernel_solve_ms": t_kernel, "pull_back_ms": t_vjp, "pull_back_with_factors_ms": t_vjp_factors}
        if len(net.bus) <= 300:
            slow = unrolled(model)
            through = jax.jit(jax.grad(lambda params: losses(params, slow)))
            t0 = time.perf_counter()
            reference = through(model.params)
            row["unrolled_compile_s"] = time.perf_counter() - t0
            row["unrolled_gradient_ms"] = median_time(
                lambda: jax.tree_util.tree_map(lambda x: x.block_until_ready(), through(model.params)), runs=3)
            ours = gradient(model.params)
            # per column: largest difference over the largest entry
            row["unrolled_agrees_to"] = max(
                float(jnp.max(jnp.abs(ours[t][c] - reference[t][c])) / (jnp.max(jnp.abs(reference[t][c])) + 1e-300))
                for t in ours for c in ours[t] if ours[t][c].size and float(jnp.max(jnp.abs(reference[t][c]))) > 1e-9)
        rows.append(row)
        print(row, flush=True)
    lines = [
        "| network | buses | parameters | losses, ms | losses and their gradient with respect to all parameters, ms | "
        "of which: Newton solve | of which: Jacobian, factorization, transposed solve | the latter with factors at hand | "
        "`pandapower.runpp`, ms | the same gradient by central differences of `pandapower.runpp`, s (computed: 2 x parameters x one run) | "
        "gradient through 8 unrolled dense Newton steps in JAX, ms | largest difference between the two gradients, per column, over the largest entry |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        lines.append(
            f"| {r['case']} | {r['buses']} | {r['parameters']} | {r['value_ms']:.1f} | {r['gradient_ms']:.1f} | "
            f"{r['kernel_solve_ms']:.1f} | {r['pull_back_ms']:.1f} | {r['pull_back_with_factors_ms']:.1f} | "
            f"{r['pandapower_runpp_ms']:.1f} | {r['finite_differences_s']:.0f} | "
            + (f"{r['unrolled_gradient_ms']:.0f} | {r['unrolled_agrees_to']:.0e} |" if "unrolled_gradient_ms" in r else "not run | |"))
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "cost.json").write_text(json.dumps(rows, indent=1))
    (RESULTS / "cost.md").write_text("# What a gradient costs\n\n" + "\n".join(lines) + "\n")


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else "all"
    jobs = {"gradients": gradients, "cost": cost}
    for name, job in jobs.items():
        if what in (name, "all"):
            job()
