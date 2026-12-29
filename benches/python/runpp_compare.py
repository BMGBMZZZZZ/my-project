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
import pandas as pd  # noqa: E402

import perunit  # noqa: E402

CASES = ["case9", "case14", "case30", "case118", "case300", "case1354pegase"]
RUNS = 25


def tap_tables(n: int = 2000, steps: int = 27) -> pp.pandapowerNet:
    """A busbar with ``n`` transformers, each with a table of its own for the positions of its tap changer."""
    net = pp.create_empty_network(sn_mva=1.0)
    hv = pp.create_bus(net, 20.0)
    lv = pp.create_buses(net, n, 0.4)
    pp.create_ext_grid(net, hv)
    pp.create_transformers_from_parameters(
        net, [hv] * n, lv, sn_mva=0.63, vn_hv_kv=20.0, vn_lv_kv=0.4, vkr_percent=1.1, vk_percent=6.0, pfe_kw=1.2,
        i0_percent=0.3, shift_degree=0.0, tap_side="hv", tap_neutral=0, tap_pos=1, tap_step_percent=2.5, tap_min=-2,
        tap_max=2, tap_changer_type="Tabular",
    )
    pp.create_loads(net, lv, 0.3, 0.05)
    step = np.tile(np.arange(steps) - steps // 2, n)
    empty = {f"{value}_{side}_percent": np.nan for value in ("vk", "vkr") for side in ("hv", "mv", "lv")}
    net["trafo_characteristic_table"] = pd.DataFrame({
        "id_characteristic": np.repeat(np.arange(n), steps), "step": step, "voltage_ratio": 1.0 + 0.025 * step,
        "angle_deg": 0.0, "vk_percent": 6.0, "vkr_percent": 1.1, **empty,
    })
    net.trafo["id_characteristic_table"] = pd.Series(np.arange(n), dtype="Int64")
    net.trafo["tap_dependency_table"] = True
    return net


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
    for name in [*CASES, "tap_tables"]:
        net = tap_tables() if name == "tap_tables" else getattr(pn, name)()
        # in pandapower's readings, so that both solve the same problem
        ours = median_ms(lambda: perunit.runpp(net, negative_i0="pandapower", voltage_dependent_loads="pandapower"))
        theirs = median_ms(lambda: pp.runpp(net))
        plain = median_ms(lambda: pp.runpp(net, numba=False, lightsim2grid=False))
        print(f"| {name} | {len(net.bus)} | {ours:.1f} | {theirs:.1f} | {plain:.1f} |")
