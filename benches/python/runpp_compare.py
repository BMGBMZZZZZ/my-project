"""perunit.runpp against pandapower.runpp: the whole call, from the tables of a
pandapower network to result tables.

A first measurement, not the benchmark of M3: one machine, a handful of
networks, wall time of the Python call. Run in the project's virtualenv after
`cargo xtask python`:

    python benches/python/runpp_compare.py
"""

import platform
import statistics
import time
import warnings

warnings.filterwarnings("ignore")

import numpy as np  # noqa: E402
import pandapower as pp  # noqa: E402
import pandapower.networks as pn  # noqa: E402

import perunit  # noqa: E402

CASES = ["case9", "case14", "case30", "case118", "case300", "case1354pegase"]
RUNS = 25


def median_ms(call) -> float:
    for _ in range(3):
        call()
    times = []
    for _ in range(RUNS):
        start = time.perf_counter()
        call()
        times.append(time.perf_counter() - start)
    return statistics.median(times) * 1e3


def installed(name: str) -> str:
    try:
        return __import__(name).__version__
    except ImportError:
        return "not installed"


if __name__ == "__main__":
    print(f"{platform.machine()}, {platform.system()}, Python {platform.python_version()}, numpy {np.__version__}, "
          f"pandapower {pp.__version__}, numba {installed('numba')}, lightsim2grid {installed('lightsim2grid')}, "
          f"perunit {perunit.__version__}; median of {RUNS} calls, ms")
    print("| network | buses | perunit.runpp | pandapower.runpp, defaults | pandapower.runpp, numba=False, lightsim2grid=False |")
    print("|---|---:|---:|---:|---:|")
    for name in CASES:
        net = getattr(pn, name)()
        # in pandapower's readings, so that both solve the same problem
        ours = median_ms(lambda: perunit.runpp(net, negative_i0="pandapower", voltage_dependent_loads="pandapower"))
        theirs = median_ms(lambda: pp.runpp(net))
        plain = median_ms(lambda: pp.runpp(net, numba=False, lightsim2grid=False))
        print(f"| {name} | {len(net.bus)} | {ours:.1f} | {theirs:.1f} | {plain:.1f} |")
