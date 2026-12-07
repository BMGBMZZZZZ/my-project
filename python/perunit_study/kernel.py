"""The three entries through which the study layer reaches the kernel.

Build a network, solve a power flow, compute short-circuit currents
(framework 9.1). The network is a pandapower network: perunit reads its
tables. It is built by the builder script of the TR4 cases
(``solvers/tr4-phase2/build_pandapower.py``), which this layer loads from a
checkout and does not copy.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from typing import Any, Iterable, Mapping

BUILDER_RELATIVE = Path("projects/tr4/solvers/tr4-phase2/build_pandapower.py")


class Kernel:
    """``build_network``, ``run_power_flow`` and ``short_circuit``.

    ``realise`` is ``build_network`` plus branch outages, with a cache: the
    builder takes most of a second, so a network is built once per set of
    balancing converters and its tables are rewritten for every case after
    that. A test holds the rewritten network against a freshly built one.
    """

    def __init__(self, builder_path: str | Path, *, cache: bool = True) -> None:
        os.environ.setdefault("NUMBA_DISABLE_JIT", "1")
        self.builder_path = Path(builder_path)
        spec = importlib.util.spec_from_file_location("perunit_study_tr4_builder", self.builder_path)
        if spec is None or spec.loader is None:
            raise FileNotFoundError(f"no builder script at {self.builder_path}")
        self._builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self._builder)
        self._cache: dict[tuple, Any] | None = {} if cache else None

    @classmethod
    def from_cases(cls, cases_root: str | Path, **kwargs: Any) -> "Kernel":
        return cls(Path(cases_root) / BUILDER_RELATIVE, **kwargs)

    # --- entry 1: build -------------------------------------------------
    def build_network(self, model: Mapping[str, Any], scenario: Mapping[str, Any], out_of_service: Iterable[str] = ()) -> Any:
        net = self._builder.build_network(model, dict(scenario))
        _set_branches(net, out_of_service)
        return net

    def realise(self, model: Mapping[str, Any], scenario: Mapping[str, Any], out_of_service: Iterable[str] = ()) -> Any:
        if self._cache is None:
            return self.build_network(model, scenario, out_of_service)
        sources = scenario.get("sources", {})
        converters = {c["id"] for c in model["converters"]}
        if any(s["mode"] == "pv" for cid, s in sources.items() if cid in converters):
            return self.build_network(model, scenario, out_of_service)
        slack = frozenset(cid for cid, s in sources.items() if cid in converters and s["mode"] == "slack")
        key = (id(model), slack)
        if key not in self._cache:
            self._cache[key] = self._builder.build_network(model, _template(model, slack))
        net = self._cache[key]
        _rewrite(net, model, scenario, out_of_service)
        return net

    # --- entry 2: power flow --------------------------------------------
    def run_power_flow(self, net: Any, *, init: str = "dc", algorithm: str = "nr", max_iteration: int | str = "auto", tolerance_mva: float = 1e-8) -> bool:
        """Solve with perunit; ``False`` if there is no solution to be had."""
        import perunit

        try:
            perunit.runpp(
                net, init=init, algorithm=algorithm, max_iteration=max_iteration, tolerance_mva=tolerance_mva,
                negative_i0="pandapower", voltage_dependent_loads="pandapower",
            )
        except perunit.SolverError:
            return False
        return bool(net.converged)

    # --- entry 3: short circuit -----------------------------------------
    def short_circuit(self, net: Any, **options: Any) -> None:
        """Three-phase short-circuit currents by perunit (``perunit.calc_sc``).

        The entry exists so that E3 has its place; no stage delivered so far
        calls it.
        """
        import perunit

        perunit.calc_sc(net, **options)


def _template(model: Mapping[str, Any], slack: frozenset[str]) -> dict[str, Any]:
    """A scenario with every element present and in the table it will stay in."""
    pcc = {g["switch_id"] for g in model.get("external_grids", [])}
    sources: dict[str, dict[str, Any]] = {g["id"]: {"mode": "pv", "p_mw": 0.0, "vm_pu": 1.0} for g in model["generators"]}
    for c in model["converters"]:
        sources[c["id"]] = {"mode": "slack", "vm_pu": 1.0} if c["id"] in slack else {"mode": "pq", "p_mw": 0.0, "q_mvar": 0.0}
    return {
        "switches": {s["id"]: s["id"] not in pcc for s in model["switches"]},
        "sources": sources,
        "loads": {x["id"]: {"in_service": True} for x in model["loads"]},
        "motors": {x["id"]: {"in_service": True} for x in model["motors"]},
        "capacitors": {x["id"]: True for x in model["capacitors"]},
    }


def _set_branches(net: Any, out_of_service: Iterable[str]) -> None:
    out = set(out_of_service)
    for asset, (table, index) in net.tr4_metadata["equipment_indices"].items():
        if table in ("line", "trafo"):
            net[table].at[index, "in_service"] = asset not in out


def _rewrite(net: Any, model: Mapping[str, Any], scenario: Mapping[str, Any], out_of_service: Iterable[str]) -> None:
    """Write a scenario into the tables of a built network, as the builder would have."""
    meta = net.tr4_metadata
    where = meta["equipment_indices"]
    switches = scenario.get("switches", {})
    for item in model["switches"]:
        net.switch.at[meta["switch_indices"][item["id"]], "closed"] = bool(switches.get(item["id"], item["default_closed"]))
    for grid in model.get("external_grids", []):
        net.ext_grid.at[where[grid["id"]][1], "in_service"] = bool(switches.get(grid["switch_id"], False))
    for table in ("generators", "converters"):
        for item in model[table]:
            setting = scenario.get("sources", {}).get(item["id"], {"mode": "off"})
            kind, index = where[item["id"]]
            mode = setting["mode"]
            if kind == "gen":
                net.gen.at[index, "in_service"] = mode != "off"
                net.gen.at[index, "p_mw"] = float(setting.get("p_mw", 0.0))
                net.gen.at[index, "vm_pu"] = float(setting.get("vm_pu", 1.0))
                net.gen.at[index, "slack"] = mode == "slack"
                net.gen.at[index, "slack_weight"] = float(mode == "slack")
            else:
                net.sgen.at[index, "in_service"] = mode != "off"
                net.sgen.at[index, "p_mw"] = float(setting.get("p_mw", 0.0))
                net.sgen.at[index, "q_mvar"] = float(setting.get("q_mvar", 0.0))
    for item in model["loads"]:
        setting = scenario.get("loads", {}).get(item["id"], {"in_service": False})
        index = where[item["id"]][1]
        net.load.at[index, "in_service"] = bool(setting["in_service"])
        net.load.at[index, "p_mw"] = float(setting.get("p_mw", item["p_mw"]))
        net.load.at[index, "q_mvar"] = float(setting.get("q_mvar", item["q_mvar"]))
    for item in model["motors"]:
        setting = scenario.get("motors", {}).get(item["id"], {"in_service": False})
        index = where[item["id"]][1]
        net.motor.at[index, "in_service"] = bool(setting["in_service"])
        net.motor.at[index, "loading_percent"] = float(setting.get("loading_percent", 100.0))
    for item in model["capacitors"]:
        net.shunt.at[where[item["id"]][1], "in_service"] = bool(scenario.get("capacitors", {}).get(item["id"], False))
    _set_branches(net, out_of_service)
