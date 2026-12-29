"""Every network of pandapower's library through perunit.runpp, against
pandapower.runpp: equal, refused (and for what), or different.

    python benches/python/library_sweep.py            # table on stdout
    python benches/python/library_sweep.py --json out.json
    python benches/python/library_sweep.py --enforce-q-lims   # with reactive limits enforced in both
    python benches/python/library_sweep.py --dc               # the DC power flow of both

The regression suite of M2: the milestone is done when no network is in the
"different" or "failed" column and what is refused is refused on purpose.
"""

import copy
import inspect
import json
import re
import sys
import warnings

warnings.filterwarnings("ignore")

import numpy as np  # noqa: E402
import pandapower as pp  # noqa: E402
import pandapower.networks as pn  # noqa: E402

import perunit  # noqa: E402

TABLES = ("res_bus", "res_line", "res_trafo", "res_ext_grid", "res_load", "res_sgen", "res_shunt", "res_gen", "res_switch", "res_trafo3w", "res_impedance", "res_ward", "res_xward", "res_storage", "res_motor", "res_dcline")
#: Constructors that need arguments, with the arguments used here.
ARGUMENTS = {
    "create_synthetic_voltage_control_lv_network": [{"network_class": c} for c in ("rural_1", "village_1", "suburb_1")],
    "create_kerber_vorstadtnetz_kabel_1": [{}],
    "create_dickert_lv_network": [{}],
    "mv_oberrhein": [{}, {"scenario": "generation"}],
    "create_cigre_network_mv": [{}, {"with_der": "pv_wind"}, {"with_der": "all"}],
    "lv_schutterwald": [{}],
    "ieee_european_lv_asymmetric": [],  # asymmetric: not a balanced power flow
}
OPTIONS = {"enforce_q_lims": True} if "--enforce-q-lims" in sys.argv else {}
DC = "--dc" in sys.argv
SKIP = re.compile(r"^(_|from_|to_|get_|add_|random_|cigre_|nw_|select_)|unbalanced|asymmetric|^case(6470|6495|6515|9241|3120|2848|2869)")


def networks():
    for name, function in sorted(vars(pn).items()):
        if not inspect.isfunction(function) or SKIP.search(name) or function.__module__.split(".")[0] != "pandapower":
            continue
        # helpers that the module imports take arguments; a network of the library needs none
        required = [p for p in inspect.signature(function).parameters.values() if p.default is p.empty and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        if required and name not in ARGUMENTS:
            continue
        for kwargs in ARGUMENTS.get(name, [{}]):
            label = name + ("(" + ", ".join(f"{k}={v!r}" for k, v in kwargs.items()) + ")" if kwargs else "")
            try:
                net = function(**kwargs)
            except Exception as error:
                yield label, type(error)  # shown, not skipped
                continue
            if hasattr(net, "bus") and len(net.bus):
                yield label, net


def ours(net):
    if DC:
        perunit.rundcpp(net, negative_i0="pandapower")
    else:
        # pandapower's readings
        limits = "pandapower" if OPTIONS else False
        perunit.runpp(net, voltage_dependent_loads="pandapower", negative_i0="pandapower", enforce_q_lims=limits)


def compare(net):
    if isinstance(net, type):
        return "not built", net.__name__
    theirs = copy.deepcopy(net)
    try:
        if DC:
            # pandapower's DC run leaves the reactive power of an earlier AC run standing
            pp.toolbox.clear_result_tables(theirs)
            pp.rundcpp(theirs)
        else:
            pp.runpp(theirs, **OPTIONS)
    except Exception as error:
        # what perunit does with a network pandapower does not solve
        try:
            ours(net)
        except Exception as own:
            return "both fail", f"{type(error).__name__}; {type(own).__name__}"
        return "pandapower fails, perunit solves", type(error).__name__
    try:
        ours(net)
    except perunit.NetworkError as error:
        return "refused", re.sub(r"^the network has elements that perunit does not model yet: ", "", str(error))[:90]
    except Exception as error:
        return "failed", f"{type(error).__name__}: {error}"[:90]
    worst, where = 0.0, ""
    for table in TABLES:
        if list(net[table].columns) != list(theirs[table].columns) or list(net[table].index) != list(theirs[table].index):
            return "different", f"{table}: other columns or row labels"
        for column in theirs[table].columns:
            a, b = net[table][column].to_numpy(float), theirs[table][column].to_numpy(float)
            # NaN and infinities have to stand in the same places
            if not np.array_equal(np.where(np.isfinite(a), 0.0, a), np.where(np.isfinite(b), 0.0, b), equal_nan=True):
                return "different", f"{table}.{column}: NaN or infinity in other rows"
            both = np.isfinite(a) & np.isfinite(b)
            if both.any():
                difference = float(np.max(np.abs(a[both] - b[both]) / np.maximum(1.0, np.abs(b[both]))))
                if difference > worst:
                    worst, where = difference, f"{table}.{column}"
    return ("equal", f"{worst:.0e}") if worst < 1e-6 else ("different", f"{where} by {worst:.1e}")


if __name__ == "__main__":
    rows = [(label, 0 if isinstance(net, type) else len(net.bus), *compare(net)) for label, net in networks()]
    counts = {}
    for row in rows:
        counts[row[2]] = counts.get(row[2], 0) + 1
    if "--json" in sys.argv:
        json.dump({"pandapower": pp.__version__, "counts": counts, "rows": rows}, open(sys.argv[sys.argv.index("--json") + 1], "w"), indent=1)
    print(f"pandapower {pp.__version__}: " + ", ".join(f"{count} {state}" for state, count in sorted(counts.items())))
    print("| network | buses | outcome | detail |\n|---|---:|---|---|")
    for label, buses, state, detail in rows:
        print(f"| {label} | {buses} | {state} | {detail} |")
