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
    balancing and voltage-holding converters and its tables are rewritten
    for every case after that. A test holds the rewritten network against a freshly built one.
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
        self._last: dict[tuple, tuple] = {}  # what the cached network was last rewritten for

    @classmethod
    def from_cases(cls, cases_root: str | Path, **kwargs: Any) -> "Kernel":
        return cls(Path(cases_root) / BUILDER_RELATIVE, **kwargs)

    # --- entry 1: build -------------------------------------------------
    def build_network(self, model: Mapping[str, Any], scenario: Mapping[str, Any], out_of_service: Iterable[str] = ()) -> Any:
        net = self._builder.build_network(model, _for_builder(scenario))
        _extend(net, model)
        _apply(net, scenario)
        _set_branches(net, out_of_service)
        return net

    def realise(self, model: Mapping[str, Any], scenario: Mapping[str, Any], out_of_service: Iterable[str] = ()) -> Any:
        if self._cache is None:
            return self.build_network(model, scenario, out_of_service)
        sources = scenario.get("sources", {})
        converters = {c["id"] for c in model["converters"]}
        slack = frozenset(cid for cid, s in sources.items() if cid in converters and s["mode"] == "slack")
        pv = frozenset(cid for cid, s in sources.items() if cid in converters and s["mode"] == "pv")
        key = (id(model), slack, pv)
        if key not in self._cache:
            net = self._builder.build_network(model, _template(model, slack, pv))
            _extend(net, model)
            self._cache[key] = net
        net = self._cache[key]
        net.tr4_metadata["cache_key"] = key
        core = (scenario.get("switches"), scenario.get("sources"), scenario.get("loads"), scenario.get("motors"), frozenset(out_of_service))
        if self._last.get(key) == core:
            _set_capacitors(net, model, scenario)  # a control step: only capacitors and taps differ
        else:
            _rewrite(net, model, scenario, out_of_service)
            self._last[key] = core
        _apply(net, scenario)
        return net

    def set_converters(self, net: Any, scenario: Mapping[str, Any], converters: Iterable[str]) -> None:
        """Write the power of some converters and the bus regulators of a scenario into a realised network.

        For a loop that solves one case again and again with nothing else
        changed (solve._regulate). The network no longer holds the scenario
        it was realised for, so the next ``realise`` writes every table.
        """
        where = net.tr4_metadata["equipment_indices"]
        for cid in converters:
            table, index = where[cid]
            if table != "sgen":
                raise ValueError(f"{cid} is not a converter in the static-generator table of this network")
            setting = scenario["sources"][cid]
            net.sgen.at[index, "p_mw"] = float(setting.get("p_mw", 0.0))
            net.sgen.at[index, "q_mvar"] = float(setting.get("q_mvar", 0.0))
        _regulators(net, scenario)
        self._last.pop(net.tr4_metadata.get("cache_key"), None)

    # --- entry 2: power flow --------------------------------------------
    def run_power_flow(self, net: Any, *, init: str = "dc", algorithm: str = "nr", max_iteration: int | str = "auto", tolerance_mva: float = 1e-8, enforce_q_lims: bool = False) -> bool:
        """Solve with perunit; ``False`` if there is no solution to be had."""
        import perunit

        try:
            perunit.runpp(
                net, init=init, algorithm=algorithm, max_iteration=max_iteration, tolerance_mva=tolerance_mva,
                negative_i0="pandapower", voltage_dependent_loads="per_load", enforce_q_lims=enforce_q_lims,
            )
        except perunit.SolverError:
            return False
        return bool(net.converged)

    # --- entry 3: short circuit -----------------------------------------
    def short_circuit(self, net: Any, **options: Any) -> None:
        """Three-phase short-circuit currents by perunit (``perunit.calc_sc``), IEC 60909-0:2016.

        Writes ``net.res_bus_sc``. Converters in the ``sgen`` table are
        current sources of ``k`` times their rated current.
        """
        import perunit

        perunit.calc_sc(net, **options)


BUILDER_KEYS = ("switches", "sources", "loads", "motors", "capacitors")


def _for_builder(scenario: Mapping[str, Any]) -> dict[str, Any]:
    """The part of a scenario the builder script knows."""
    return {k: scenario[k] for k in BUILDER_KEYS if k in scenario}


def _extend(net: Any, model: Mapping[str, Any]) -> None:
    """What the builder leaves out and later stages need, added once per built network.

    A constant-impedance load per motor, out of service, that stands for the
    locked rotor during a start (framework 6.5); and the columns the
    short-circuit calculation reads: rated power factor of the generators,
    rated efficiency and power factor of the motors, the current multiple
    ``k`` of the converters. All values are those of the network file.
    """
    import pandapower as pp

    meta = net.tr4_metadata
    where = meta["equipment_indices"]
    starts = {}
    for item in model["motors"]:
        bus = int(net.motor.at[where[item["id"]][1], "bus"])
        starts[item["id"]] = int(pp.create_load(
            net, bus, p_mw=0.0, q_mvar=0.0, const_z_p_percent=100.0, const_z_q_percent=100.0,
            name=f"START_{item['id']}", in_service=False,
        ))
        net.motor.at[where[item["id"]][1], "efficiency_n_percent"] = float(item["efficiency_percent"])
        net.motor.at[where[item["id"]][1], "cos_phi_n"] = float(item["cos_phi"])
    meta["start_indices"] = starts
    for item in model["generators"]:
        net.gen.at[where[item["id"]][1], "cos_phi"] = float(item["cos_phi"])
    for item in model["converters"]:
        table, index = where[item["id"]]
        if table == "sgen":
            net.sgen.at[index, "k"] = float(item["sc_reference"]["current_multiple_pu"])


def _apply(net: Any, scenario: Mapping[str, Any]) -> None:
    """The parts of a scenario the builder does not know: taps, reactive limits, a starting motor."""
    meta = net.tr4_metadata
    where = meta["equipment_indices"]
    changer = scenario.get("tap_changer")
    if changer is not None:
        for trafo, position in scenario.get("taps", {}).items():
            index = where[trafo][1]
            controlled = trafo in changer["transformers"]
            if not controlled and position != 0:
                raise ValueError(f"{trafo} has no tap changer; its position cannot be {position}")
            if controlled:
                net.trafo.at[index, "tap_side"] = changer["side"]
                net.trafo.at[index, "tap_neutral"] = 0
                net.trafo.at[index, "tap_min"] = -int(changer["steps_each_side"])
                net.trafo.at[index, "tap_max"] = int(changer["steps_each_side"])
                net.trafo.at[index, "tap_step_percent"] = float(changer["step_percent"])
                net.trafo.at[index, "tap_pos"] = int(position)
                net.trafo.at[index, "tap_changer_type"] = "Ratio"
    _regulators(net, scenario)
    limits = scenario.get("q_limits", {})
    for asset, (table, index) in where.items():
        if table == "gen":
            low, high = limits.get(asset, (float("nan"), float("nan")))
            net.gen.at[index, "min_q_mvar"] = low
            net.gen.at[index, "max_q_mvar"] = high
    for motor, index in meta["start_indices"].items():
        p, q = scenario.get("motor_starts", {}).get(motor, (None, None))
        net.load.at[index, "in_service"] = p is not None
        net.load.at[index, "p_mw"] = float(p or 0.0)
        net.load.at[index, "q_mvar"] = float(q or 0.0)


def _regulators(net: Any, scenario: Mapping[str, Any]) -> None:
    """A voltage source at a bus, standing for the converters that regulate it (solve._regulate); out of service otherwise."""
    meta = net.tr4_metadata
    regulators = scenario.get("bus_regulators", {})
    have = meta.setdefault("regulator_indices", {})
    for bus in regulators:
        if bus not in have:
            import pandapower as pp

            index = meta["ac_bus_indices"][bus]
            have[bus] = int(pp.create_gen(
                net, index, p_mw=0.0, vm_pu=1.0, name=f"VREG_{bus}", in_service=False,
                vn_kv=float(net.bus.at[index, "vn_kv"]), sn_mva=1.0, xdss_pu=0.2, rdss_ohm=0.0, cos_phi=0.8,
            ))
    for bus, index in have.items():
        setting = regulators.get(bus)
        net.gen.at[index, "in_service"] = setting is not None
        net.gen.at[index, "slack"] = bool(setting and setting["slack"])
        net.gen.at[index, "slack_weight"] = float(bool(setting and setting["slack"]))
        net.gen.at[index, "vm_pu"] = float(setting["vm_pu"]) if setting else 1.0
        net.gen.at[index, "p_mw"] = 0.0


def _template(model: Mapping[str, Any], slack: frozenset[str], pv: frozenset[str] = frozenset()) -> dict[str, Any]:
    """A scenario with every element present and in the table it will stay in."""
    pcc = {g["switch_id"] for g in model.get("external_grids", [])}
    sources: dict[str, dict[str, Any]] = {g["id"]: {"mode": "pv", "p_mw": 0.0, "vm_pu": 1.0} for g in model["generators"]}
    for c in model["converters"]:
        if c["id"] in slack:
            sources[c["id"]] = {"mode": "slack", "vm_pu": 1.0}
        elif c["id"] in pv:
            sources[c["id"]] = {"mode": "pv", "p_mw": 0.0, "vm_pu": 1.0}
        else:
            sources[c["id"]] = {"mode": "pq", "p_mw": 0.0, "q_mvar": 0.0}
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
    _set_capacitors(net, model, scenario)
    _set_branches(net, out_of_service)


def _set_capacitors(net: Any, model: Mapping[str, Any], scenario: Mapping[str, Any]) -> None:
    where = net.tr4_metadata["equipment_indices"]
    for item in model["capacitors"]:
        net.shunt.at[where[item["id"]][1], "in_service"] = bool(scenario.get("capacitors", {}).get(item["id"], False))
