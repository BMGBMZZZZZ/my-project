"""Three things a gradient is for, each checked against something independent.

    python demos.py voltvar     # reactive setpoints that minimise losses, against pandapower's OPF
    python demos.py estimate    # tap position and cable lengths from voltage measurements
    python demos.py ranking     # which parameters a voltage and a loading depend on most
    python demos.py all

Writes results/demos.json.
"""

from __future__ import annotations

import copy
import json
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
import scipy.optimize  # noqa: E402

import pudiff  # noqa: E402

RESULTS = Path(__file__).parent / "results"


def campus():
    """A synthetic 110/10 kV supply of a large load, made for these demos: two
    110 kV lines, two 63 MVA transformers with tap changers, five 10 kV cable
    feeders of 10 MW each, 6 MW of PV and a capacitor bank. Not a real plant."""
    net = pp.create_empty_network(sn_mva=100.0, name="campus")
    grid = pp.create_bus(net, 110.0, name="grid")
    station = pp.create_bus(net, 110.0, name="110 kV station")
    main = pp.create_bus(net, 10.0, name="10 kV main")
    pp.create_ext_grid(net, grid, vm_pu=1.03)
    for _ in range(2):
        pp.create_line(net, grid, station, 12.0, "243-AL1/39-ST1A 110.0")
        pp.create_transformer(net, station, main, "63 MVA 110/10 kV")
    net.trafo["tap_pos"] = -2.0
    for k, (length, p) in enumerate([(1.2, 10.0), (1.8, 10.0), (2.4, 10.0), (3.0, 10.0), (3.6, 10.0)]):
        hall = pp.create_bus(net, 10.0, name=f"hall {k + 1}")
        pp.create_line(net, main, hall, length, "NA2XS2Y 1x240 RM/25 6/10 kV", parallel=4)
        pp.create_load(net, hall, p, p * 0.33, name=f"hall {k + 1}")
    pp.create_sgen(net, 7, 6.0, 0.0, name="PV")
    pp.create_shunt(net, main, -8.0, name="capacitor bank")
    return net


def voltvar():
    """case33bw with six inverters of 0.4 MW. Their reactive power, within
    +-0.3 Mvar each, is chosen to minimise the losses."""
    net = pn.case33bw()
    buses = [5, 11, 17, 21, 24, 32]
    for bus in buses:
        pp.create_sgen(net, bus, 0.4, 0.0, controllable=True, min_p_mw=0.4, max_p_mw=0.4, min_q_mvar=-0.3, max_q_mvar=0.3)
    base = copy.deepcopy(net)
    pp.runpp(base)
    losses_before = float(base.res_line.pl_mw.sum())

    model = pudiff.from_pandapower(net, warm_start=True)
    controlled = np.arange(len(model.index["sgen"]))[-len(buses):]

    def losses(q):
        params = {**model.params, "sgen": {**model.params["sgen"], "q_mvar": model.params["sgen"]["q_mvar"].at[controlled].set(q)}}
        vm, va = model.solve(params)
        return model.results(params, vm, va)["losses_mw"]

    value_and_gradient = jax.jit(jax.value_and_grad(losses))
    calls = [0]

    def objective(q):
        calls[0] += 1
        value, gradient = value_and_gradient(jnp.asarray(q))
        return float(value), np.asarray(gradient)

    value_and_gradient(jnp.zeros(len(buses)))  # compile
    t = time.perf_counter()
    found = scipy.optimize.minimize(objective, np.zeros(len(buses)), jac=True, method="L-BFGS-B", bounds=[(-0.3, 0.3)] * len(buses),
                                    options={"ftol": 1e-14, "gtol": 1e-10})
    seconds = time.perf_counter() - t

    # pandapower's optimal power flow on the same problem: the cheapest import is the smallest loss.
    opf = copy.deepcopy(net)
    opf.poly_cost = opf.poly_cost.iloc[:0]
    pp.create_poly_cost(opf, 0, "ext_grid", cp1_eur_per_mw=1.0)
    # wide voltage limits, so that both solve the same problem; the grid bus stays at its setpoint
    opf.bus["min_vm_pu"], opf.bus["max_vm_pu"] = 0.8, 1.2
    grid_bus = opf.ext_grid.bus.iloc[0]
    opf.bus.loc[grid_bus, ["min_vm_pu", "max_vm_pu"]] = opf.ext_grid.vm_pu.iloc[0]
    t = time.perf_counter()
    pp.runopp(opf)
    opf_seconds = time.perf_counter() - t
    q_opf = opf.res_sgen.q_mvar.to_numpy()[-len(buses):]
    # ... and with the tolerances of its interior-point solver tightened
    tight = copy.deepcopy(opf)
    pp.runopp(tight, PDIPM_GRADTOL=1e-10, PDIPM_COMPTOL=1e-10, PDIPM_COSTTOL=1e-12, PDIPM_FEASTOL=1e-10, OPF_VIOLATION=1e-10)
    q_tight = tight.res_sgen.q_mvar.to_numpy()[-len(buses):]

    # both sets of setpoints, evaluated by pandapower's own power flow
    def evaluated(q):
        check = copy.deepcopy(net)
        check.sgen.loc[check.sgen.index[-len(buses):], "q_mvar"] = q
        pp.runpp(check, tolerance_mva=1e-10)
        return float(check.res_line.pl_mw.sum()), float(check.res_bus.vm_pu.min())

    ours, theirs, theirs_tight = evaluated(found.x), evaluated(q_opf), evaluated(q_tight)
    return {
        "network": "case33bw with six inverters", "losses_before_kw": losses_before * 1e3, "vm_min_before": float(base.res_bus.vm_pu.min()),
        "gradient": {"q_mvar": [float(x) for x in found.x], "losses_kw": ours[0] * 1e3, "vm_min": ours[1],
                     "power_flows": calls[0], "seconds": seconds},
        "pandapower_opf": {"q_mvar": [float(x) for x in q_opf], "losses_kw": theirs[0] * 1e3, "vm_min": theirs[1], "seconds": opf_seconds},
        "pandapower_opf_tight_tolerances": {"q_mvar": [float(x) for x in q_tight], "losses_kw": theirs_tight[0] * 1e3,
                                            "vm_min": theirs_tight[1]},
        "largest_difference_mvar": float(np.abs(found.x - q_tight).max()),
    }


def estimate():
    """The campus network as it is, measured; a model of it with a wrong tap
    position and wrong cable lengths. Fit the model to the measurements."""
    rng = np.random.default_rng(7)
    truth = campus()
    truth.trafo["tap_pos"] = -4.0
    true_lengths = np.array([1.2, 2.3, 2.4, 2.2, 3.6])  # feeders 2 and 4 are not as drawn
    truth.line.loc[truth.line.index[2:], "length_km"] = true_lengths
    pp.runpp(truth, tolerance_mva=1e-10)
    sigma = 5e-4  # 0.05 % of nominal voltage
    measured = truth.res_bus.vm_pu.to_numpy() + rng.normal(0.0, sigma, len(truth.bus))

    model = pudiff.from_pandapower(campus(), warm_start=True)  # drawings: tap -2, lengths as designed
    feeders = np.arange(2, 7)

    def misfit(x):
        tap, lengths = x[0], x[1:]
        params = {
            **model.params,
            "trafo": {**model.params["trafo"], "tap_pos": jnp.full(2, tap)},
            "line": {**model.params["line"], "length_km": model.params["line"]["length_km"].at[feeders].set(lengths)},
        }
        vm, _ = model.solve(params)
        return jnp.sum(((vm - measured) / sigma) ** 2)

    value_and_gradient = jax.jit(jax.value_and_grad(misfit))
    calls = [0]

    def objective(x):
        calls[0] += 1
        value, gradient = value_and_gradient(jnp.asarray(x))
        return float(value), np.asarray(gradient)

    start = np.array([-2.0, 1.2, 1.8, 2.4, 3.0, 3.6])
    found = scipy.optimize.minimize(objective, start, jac=True, method="L-BFGS-B",
                                    bounds=[(-9, 9)] + [(0.1, 10.0)] * 5)
    # with the tap fixed at the nearest step, fit the lengths again
    tap = float(np.round(found.x[0]))
    def with_tap(lengths):
        value, gradient = objective(np.concatenate([[tap], lengths]))
        return value, gradient[1:]

    refit = scipy.optimize.minimize(with_tap, found.x[1:], jac=True, method="L-BFGS-B", bounds=[(0.1, 10.0)] * 5)
    return {
        "network": "synthetic campus, 8 buses", "measurements": "8 voltage magnitudes, noise 0.05 %",
        "unknowns": "one tap position (both transformers), five cable lengths",
        "true": {"tap_pos": -4.0, "length_km": true_lengths.tolist()},
        "start": {"tap_pos": -2.0, "length_km": start[1:].tolist()},
        "found_continuous": {"tap_pos": float(found.x[0]), "length_km": [float(x) for x in found.x[1:]]},
        "found_with_tap_rounded": {"tap_pos": tap, "length_km": [float(x) for x in refit.x], "misfit": float(refit.fun)},
        "misfit_at_start": float(objective(start)[0]), "power_flows": calls[0],
    }


def ranking():
    """One transformer out. Which columns move the voltage of the farthest
    hall and the loading of the remaining transformer most? One gradient per
    output gives the answer for every column of every element; pandapower
    then checks the top of the list by changing each value by 1 %."""
    net = campus()
    net.trafo.loc[1, "in_service"] = False
    model = pudiff.from_pandapower(net)
    hall = len(net.bus) - 1

    def both(params):
        vm, va = model.solve(params)
        res = model.results(params, vm, va)
        return jnp.stack([vm[hall], res["trafo"]["loading_percent"][0]])

    base = np.asarray(both(model.params))
    jacobian = jax.jacrev(both)(model.params)
    names = ["vm_pu of hall 5", "loading_percent of the transformer in service"]
    out = {"network": "synthetic campus, one transformer out", "base": dict(zip(names, map(float, base))), "ranking": {}}
    for o, name in enumerate(names):
        entries = []
        for table, columns in jacobian.items():
            for column, values in columns.items():
                x = np.asarray(model.params[table][column])
                for k, derivative in enumerate(np.asarray(values)[o]):
                    # percent of change of the output per percent of change of the value
                    entries.append((float(derivative * x[k] / base[o]), table, int(model.index[table][k]), column, float(x[k])))
        entries.sort(key=lambda e: -abs(e[0]))
        top = []
        for elasticity, table, index, column, x in entries[:8]:
            changed = copy.deepcopy(net)
            changed[table][column] = changed[table][column].astype(float)
            changed[table].at[index, column] = x * 1.01
            pp.runpp(changed, tolerance_mva=1e-10)
            after = changed.res_bus.vm_pu.iloc[hall] if o == 0 else changed.res_trafo.loading_percent.iloc[0]
            top.append({"element": f"{table}[{index}].{column}", "value": x, "percent_per_percent": elasticity,
                        "pandapower_after_plus_1_percent": (float(after) / base[o] - 1.0) * 100.0})
        out["ranking"][name] = top
    out["parameters"] = sum(int(np.size(v)) for t in model.params.values() for v in t.values())
    return out


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else "all"
    jobs = {"voltvar": voltvar, "estimate": estimate, "ranking": ranking}
    done = {}
    path = RESULTS / "demos.json"
    if path.exists():
        done = json.loads(path.read_text())
    for name, job in jobs.items():
        if what in (name, "all"):
            done[name] = job()
            print(json.dumps(done[name], indent=1))
    RESULTS.mkdir(exist_ok=True)
    path.write_text(json.dumps(done, indent=1))
