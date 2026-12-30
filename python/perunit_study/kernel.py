"""The three entries through which the study layer reaches the kernel.

Build a network, solve a power flow, compute short-circuit currents
(framework 9.1). The network is a pandapower network: perunit reads its
tables. It is built by the builder script of the TR4 cases
(``solvers/tr4-phase2/build_pandapower.py``), which this layer loads from a
checkout and does not copy.
"""

from __future__ import annotations

import copy
import importlib.util
import os
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

BUILDER_RELATIVE = Path("projects/tr4/solvers/tr4-phase2/build_pandapower.py")


class Kernel:
    """``build_network``, ``run_power_flow`` and ``short_circuit``.

    ``realise`` is ``build_network`` plus branch outages, with a cache: the
    builder takes most of a second, so a network is built once per set of
    balancing and voltage-holding converters and its tables are rewritten
    for every case after that. A test holds the rewritten network against a freshly built one.

    Models and scenarios are told apart by what they hold, compared with a
    copy of what they held (0.06 ms for a TR4 model): two of equal content
    are the same, and one changed in place since is another. The networks
    of the last :data:`MODELS_KEPT` models are kept.
    """

    def __init__(self, builder_path: str | Path, *, cache: bool = True, fast: bool = True, backend: str | None = None) -> None:
        os.environ.setdefault("NUMBA_DISABLE_JIT", "1")
        # which program solves: perunit, or pandapower for a cross-check of the whole study (the same networks, the same calls).
        # Read from the environment where it is not given, so that the worker processes of a run solve with the same one.
        self.backend = backend or os.environ.get(BACKEND_VARIABLE, "perunit")
        if self.backend not in BACKENDS:
            raise ValueError(f"unknown backend {self.backend!r}; one of {BACKENDS}")
        self.builder_path = Path(builder_path)
        spec = importlib.util.spec_from_file_location("perunit_study_tr4_builder", self.builder_path)
        if spec is None or spec.loader is None:
            raise FileNotFoundError(f"no builder script at {self.builder_path}")
        self._builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self._builder)
        _write_result_tables_as_tables()
        self.fast = fast  # solve without the round trip through pandas (run_power_flow)
        # the networks built, by model (a copy of it) and balancing and voltage-holding converters; the model used last comes last
        self._cache: list[tuple[Mapping[str, Any], dict[tuple, Any]]] | None = [] if cache else None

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

    def _built(self, model: Mapping[str, Any]) -> dict[tuple, Any]:
        """The networks kept for this model."""
        for position in range(len(self._cache) - 1, -1, -1):
            if self._cache[position][0] == model:
                entry = self._cache.pop(position)
                break
        else:
            entry = (copy.deepcopy(model), {})
        self._cache.append(entry)
        del self._cache[:-MODELS_KEPT]
        return entry[1]

    def realise(self, model: Mapping[str, Any], scenario: Mapping[str, Any], out_of_service: Iterable[str] = ()) -> Any:
        """The network of a model in a scenario, with these branches out.

        With the cache it is one network for all scenarios with the same
        balancing and voltage-holding converters: the next call may write
        another scenario into the network this one returned.
        """
        if self._cache is None:
            return self.build_network(model, scenario, out_of_service)
        sources = scenario.get("sources", {})
        converters = {c["id"] for c in model["converters"]}
        slack = frozenset(cid for cid, s in sources.items() if cid in converters and s["mode"] == "slack")
        pv = frozenset(cid for cid, s in sources.items() if cid in converters and s["mode"] == "pv")
        built = self._built(model)
        net = built.get((slack, pv))
        if net is None:
            net = self._builder.build_network(model, _template(model, slack, pv))
            _extend(net, model)
            built[slack, pv] = net
        meta = net.tr4_metadata
        core = (scenario.get("switches"), scenario.get("sources"), scenario.get("loads"), scenario.get("motors"), frozenset(out_of_service))
        if meta.get("written_for") == core:
            _set_capacitors(net, model, scenario)  # a control step: only capacitors and taps differ
        else:
            meta["written_for"] = None  # until all of it is
            _rewrite(net, model, scenario, core[-1])
            meta["written_for"] = copy.deepcopy(core)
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
            _put(net, "sgen", index, "p_mw", float(setting.get("p_mw", 0.0)))
            _put(net, "sgen", index, "q_mvar", float(setting.get("q_mvar", 0.0)))
        _regulators(net, scenario)
        net.tr4_metadata["written_for"] = None

    # --- entry 2: power flow --------------------------------------------
    def run_power_flow(self, net: Any, *, init: str = "dc", algorithm: str = "nr", max_iteration: int | str = "auto", tolerance_mva: float = 1e-8, enforce_q_lims: bool = False) -> bool:
        """Solve with perunit; ``False`` if there is no solution to be had.

        A network of this layer (one with ``tr4_metadata``) takes the short
        way: its tables are turned into the solver's arrays once and kept in
        step by ``_put``, and the result tables are held as the solver
        returned them (:class:`ResultTable`). The solver and its options are
        those of ``perunit.runpp``; only the conversion to and from pandas is
        left out, which took nearly all of the time. What they refuse is
        refused, and what they warn of is warned of.
        ``PERUNIT_STUDY_CHECK_TABLES=1`` holds the kept arrays against a
        fresh conversion before every solve.
        """
        if self.backend == "pandapower":
            return _pandapower_power_flow(net, init=init, algorithm=algorithm, max_iteration=max_iteration, tolerance_mva=tolerance_mva, enforce_q_lims=enforce_q_lims)
        import perunit
        from perunit import _native, _network

        if not self.fast or "tr4_metadata" not in net:
            try:
                perunit.runpp(
                    net, init=init, algorithm=algorithm, max_iteration=max_iteration, tolerance_mva=tolerance_mva,
                    negative_i0="pandapower", voltage_dependent_loads="per_load", enforce_q_lims=enforce_q_lims,
                )
            except perunit.SolverError:
                return False
            return bool(net.converged)
        meta = net.tr4_metadata
        init, algorithm, tolerance_mva, max_iteration, limits = _network._solver_options(init, algorithm, tolerance_mva, max_iteration, enforce_q_lims)
        try:
            tables = meta.get("native_tables")
            if tables is None or enforce_q_lims not in meta["native_checked"]:
                _network._refuse_what_is_not_modelled(net, bool(enforce_q_lims))
                if tables is None:
                    tables = _mirror(net)
                meta["native_checked"].add(enforce_q_lims)
            if os.environ.get("PERUNIT_STUDY_CHECK_TABLES") == "1":
                _same_tables(tables, _network._tables(net))
            out = _native.run_network(
                tables, float(net["f_hz"]), float(net["sn_mva"]), init, tolerance_mva, max_iteration,
                False, False, limits, algorithm,
            )
        except perunit.SolverError:
            _network._forget_results(net)
            return False
        except Exception:
            _network._forget_results(net)
            raise
        _network._warn(out["caveats"])
        if not out["converged"]:
            _network._forget_results(net)
            return False
        for name, table in out["tables"].items():
            net[name] = ResultTable(table)
        net["converged"] = True
        return True

    # --- entry 3: short circuit -----------------------------------------
    def short_circuit(self, net: Any, **options: Any) -> None:
        """Short-circuit currents by perunit (``perunit.calc_sc``), IEC 60909-0:2016.

        Three-phase faults, or with ``fault="1ph"``, ``"2ph"`` or ``"2ph-g"``
        unbalanced ones. Writes ``net.res_bus_sc``. Converters in the
        ``sgen`` table are current sources of ``k`` times their rated
        current, in the positive sequence of every kind of fault.
        """
        if self.backend == "pandapower":
            import pandapower.shortcircuit

            pandapower.shortcircuit.calc_sc(net, **options)
            return
        import perunit

        perunit.calc_sc(net, **options)


MODELS_KEPT = 8
"""How many models a kernel keeps the built networks of. A study has a handful of topologies."""

BACKENDS = ("perunit", "pandapower")
BACKEND_VARIABLE = "PERUNIT_STUDY_BACKEND"


def _pandapower_power_flow(net: Any, *, init: str, algorithm: str, max_iteration: int | str, tolerance_mva: float, enforce_q_lims: bool) -> bool:
    """The same power flow by ``pandapower.runpp``; ``False`` if it finds no solution.

    The options are those perunit is called with. A network whose loads
    pandapower reads otherwise than perunit is refused
    (:func:`_loads_read_otherwise`): the two would differ by that reading and
    not by the solve.
    """
    import pandapower
    from pandapower.auxiliary import LoadflowNotConverged

    try:
        pandapower.runpp(net, init=init, algorithm=algorithm, max_iteration=max_iteration, tolerance_mva=tolerance_mva, enforce_q_lims=enforce_q_lims, calculate_voltage_angles=True, numba=False)
    except LoadflowNotConverged:
        net["converged"] = False
    buses = _loads_read_otherwise(net)
    if buses:
        raise ValueError(
            f"at bus {', '.join(map(str, buses))} a load follows the voltage beside others, or something else, that does not; "
            "pandapower takes one share of constant impedance for all of it: no cross-check with it"
        )
    return bool(net.converged)


POWERS = {
    "motor": ["pn_mech_mw"], "sgen": ["p_mw", "q_mvar"], "storage": ["p_mw", "q_mvar"], "ward": ["ps_mw", "qs_mvar"], "xward": ["ps_mw", "qs_mvar"],
}  # fmt: skip
"""What pandapower adds to the loads of a bus, and the columns that say how much."""


def _loads_read_otherwise(net: Any) -> list[int]:
    """The buses of the loads that ``pandapower.runpp`` has read otherwise than perunit does.

    perunit goes by the shares of constant impedance and constant current
    of every load. pandapower has one of each per bus, or per group of
    buses that closed switches join: the mean over the loads in service
    there. It goes for all that is fed in or taken there, motors and
    converters included. The two are the same where all loads have the same
    shares and nothing else is there. ``net`` is one pandapower has solved,
    or tried to: it says which buses are joined.
    """
    loads = net["load"][net["load"]["in_service"].to_numpy(bool)]
    shares = [column for column in loads.columns if column.startswith("const_")]
    if not shares or loads.empty:
        return []
    joined = net["_pd2ppc_lookups"]["bus"]
    beside: set[int] = set()
    for table, powers in POWERS.items():
        rows = net[table]
        moves = rows["in_service"].to_numpy(bool) & (rows[powers].fillna(0.0) != 0.0).any(axis=1).to_numpy(bool)
        beside.update(joined[rows["bus"].to_numpy()[moves]])
    found: list[int] = []
    for row, here in loads.groupby(joined[loads["bus"].to_numpy()]):
        kinds = here[shares].fillna(0.0).drop_duplicates()
        if len(kinds) > 1 or (kinds.to_numpy() != 0.0).any() and row in beside:
            found += sorted(set(here["bus"]))
    return found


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
    import pandas as pd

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
    # how the tap changers stand where a scenario says nothing of them
    meta["taps_as_built"] = {
        int(index): {column: nothing if pd.isna(net.trafo.at[index, column]) else net.trafo.at[index, column] for column, nothing in TAP_COLUMNS.items()}
        for table, index in where.values()
        if table == "trafo"
    }
    for item in model["generators"]:
        net.gen.at[where[item["id"]][1], "cos_phi"] = float(item["cos_phi"])
    for item in model["converters"]:
        table, index = where[item["id"]]
        if table == "sgen":
            _put(net, "sgen", index, "k", float(item["sc_reference"]["current_multiple_pu"]))


TAP_COLUMNS = {
    "tap_side": None, "tap_changer_type": None, "tap_pos": float("nan"), "tap_neutral": float("nan"),
    "tap_min": float("nan"), "tap_max": float("nan"), "tap_step_percent": float("nan"),
}  # fmt: skip
"""What a scenario sets of a tap changer, and what the column holds where there is none."""


class ResultTable:
    """A result table as the solver returned it: columns of numbers and the row labels.

    ``value`` reads one number. Whatever else is read is asked of the
    DataFrame that ``perunit.runpp`` would have written, which is built at
    that moment. To calculate with the table or to change it, take ``frame``.
    """

    __slots__ = ("columns", "index", "_rows", "_frame")

    def __init__(self, table: Mapping[str, Any]) -> None:
        self.columns, self.index = table["columns"], table["index"]
        self._rows: dict[int, int] | None = None
        self._frame: Any = None

    def value(self, index: int, column: str) -> float:
        if self._rows is None:
            self._rows = {int(label): row for row, label in enumerate(self.index)}
        return float(self.columns[column][self._rows[index]])

    @property
    def frame(self) -> Any:
        if self._frame is None:
            import pandas as pd

            self._frame = pd.DataFrame(self.columns, index=pd.Index(self.index))
        return self._frame

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        return getattr(self.frame, name)

    def __getitem__(self, key: Any) -> Any:
        return self.frame[key]

    def __len__(self) -> int:
        return len(self.index)

    # Python looks these up on the class and does not ask __getattr__
    def __iter__(self) -> Iterator[str]:
        return iter(self.columns)

    def __contains__(self, key: Any) -> bool:
        return key in self.columns

    def __array__(self, *how: Any, **more: Any) -> Any:
        return self.frame.__array__(*how, **more)


def _write_result_tables_as_tables() -> None:
    """Has pandapower write a :class:`ResultTable` to a file as the DataFrame it stands for.

    Its writer turns what it does not know into text, and the results would
    be lost without a word.
    """
    from pandapower.io_utils import to_serializable

    to_serializable.register(ResultTable, lambda table: to_serializable(table.frame))


def value(net: Any, table: str, index: int, column: str) -> float:
    """One number of a result table, whichever way the table is held."""
    held = net[table]
    return held.value(index, column) if isinstance(held, ResultTable) else float(held.at[index, column])


def stale(net: Any) -> None:
    """The tables of ``net`` were written past ``_put``: the solver's arrays are made anew at the next solve."""
    net.tr4_metadata["native_tables"] = None


def _mirror(net: Any) -> dict[str, dict[str, Any]]:
    """The solver's arrays of a network, as copies of their own, and where each row label sits."""
    import numpy as np
    from perunit import _native, _network

    tables = {
        name: {column: list(held) if isinstance(held, list) else np.array(held) for column, held in entry.items()}
        for name, entry in _network._tables(net).items()
    }
    meta = net.tr4_metadata
    meta["native_tables"] = tables
    meta["native_rows"] = {name: {int(label): row for row, label in enumerate(entry["index"])} for name, entry in tables.items()}
    meta["native_schema"] = {name: {column for column, _, _ in columns} for name, columns in _native.schema().items()}
    meta["native_checked"] = set()
    return tables


def _put(net: Any, table: str, index: int, column: str, new: Any) -> None:
    """Write one cell of a table, into the DataFrame and into the solver's arrays; nothing if it holds the value already."""
    meta = net.tr4_metadata
    tables = meta.get("native_tables")
    if tables is not None:
        held = tables.get(table, {}).get(column)
        if held is not None:
            row = meta["native_rows"][table][index]
            old = held[row]
            if old == new or (old != old and new != new):
                return
            held[row] = new
        elif column in meta["native_schema"].get(table, ()):
            stale(net)  # a column the solver reads and the table did not have
    net[table].at[index, column] = new


def _same_tables(kept: Mapping[str, Mapping[str, Any]], fresh: Mapping[str, Mapping[str, Any]]) -> None:
    import numpy as np

    if kept.keys() != fresh.keys():
        raise AssertionError(f"kept tables {sorted(kept)} differ from {sorted(fresh)}")
    for name, entry in fresh.items():
        if kept[name].keys() != entry.keys():
            raise AssertionError(f"table {name}: kept columns {sorted(kept[name])} differ from {sorted(entry)}")
        for column, values in entry.items():
            mine = kept[name][column]
            same = list(mine) == list(values) if isinstance(values, list) else np.array_equal(mine, values, equal_nan=np.asarray(values).dtype.kind == "f")
            if not same:
                raise AssertionError(f"{name}.{column}: the kept array differs from the table")


def _apply(net: Any, scenario: Mapping[str, Any]) -> None:
    """The parts of a scenario the builder does not know: taps, reactive limits, a starting motor."""
    meta = net.tr4_metadata
    where = meta["equipment_indices"]
    changer = scenario.get("tap_changer")
    settings = {}
    for trafo, position in (scenario.get("taps", {}) if changer is not None else {}).items():
        if trafo in changer["transformers"]:
            steps = int(changer["steps_each_side"])
            settings[where[trafo][1]] = {
                "tap_side": changer["side"], "tap_changer_type": "Ratio", "tap_pos": int(position), "tap_neutral": 0,
                "tap_min": -steps, "tap_max": steps, "tap_step_percent": float(changer["step_percent"]),
            }  # fmt: skip
        elif position != 0:
            raise ValueError(f"{trafo} has no tap changer; its position cannot be {position}")
    # the network may hold those of an earlier scenario
    for index, as_built in meta["taps_as_built"].items():
        for column, new in settings.get(index, as_built).items():
            _put(net, "trafo", index, column, new)
    _regulators(net, scenario)
    limits = scenario.get("q_limits", {})
    for asset, (table, index) in where.items():
        if table == "gen":
            low, high = limits.get(asset, (float("nan"), float("nan")))
            _put(net, "gen", index, "min_q_mvar", low)
            _put(net, "gen", index, "max_q_mvar", high)
    for motor, index in meta["start_indices"].items():
        p, q = scenario.get("motor_starts", {}).get(motor, (None, None))
        _put(net, "load", index, "in_service", p is not None)
        _put(net, "load", index, "p_mw", float(p or 0.0))
        _put(net, "load", index, "q_mvar", float(q or 0.0))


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
            stale(net)
    for bus, index in have.items():
        setting = regulators.get(bus)
        _put(net, "gen", index, "in_service", setting is not None)
        _put(net, "gen", index, "slack", bool(setting and setting["slack"]))
        _put(net, "gen", index, "slack_weight", float(bool(setting and setting["slack"])))
        _put(net, "gen", index, "vm_pu", float(setting["vm_pu"]) if setting else 1.0)
        _put(net, "gen", index, "p_mw", 0.0)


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
            _put(net, table, index, "in_service", asset not in out)


def _rewrite(net: Any, model: Mapping[str, Any], scenario: Mapping[str, Any], out_of_service: Iterable[str]) -> None:
    """Write a scenario into the tables of a built network, as the builder would have."""
    meta = net.tr4_metadata
    where = meta["equipment_indices"]
    switches = scenario.get("switches", {})
    for item in model["switches"]:
        _put(net, "switch", meta["switch_indices"][item["id"]], "closed", bool(switches.get(item["id"], item["default_closed"])))
    for grid in model.get("external_grids", []):
        _put(net, "ext_grid", where[grid["id"]][1], "in_service", bool(switches.get(grid["switch_id"], False)))
    for table in ("generators", "converters"):
        for item in model[table]:
            setting = scenario.get("sources", {}).get(item["id"], {"mode": "off"})
            kind, index = where[item["id"]]
            mode = setting["mode"]
            if kind == "gen":
                _put(net, "gen", index, "in_service", mode != "off")
                _put(net, "gen", index, "p_mw", float(setting.get("p_mw", 0.0)))
                _put(net, "gen", index, "vm_pu", float(setting.get("vm_pu", 1.0)))
                _put(net, "gen", index, "slack", mode == "slack")
                _put(net, "gen", index, "slack_weight", float(mode == "slack"))
            else:
                _put(net, "sgen", index, "in_service", mode != "off")
                _put(net, "sgen", index, "p_mw", float(setting.get("p_mw", 0.0)))
                _put(net, "sgen", index, "q_mvar", float(setting.get("q_mvar", 0.0)))
    for item in model["loads"]:
        setting = scenario.get("loads", {}).get(item["id"], {"in_service": False})
        index = where[item["id"]][1]
        _put(net, "load", index, "in_service", bool(setting["in_service"]))
        _put(net, "load", index, "p_mw", float(setting.get("p_mw", item["p_mw"])))
        _put(net, "load", index, "q_mvar", float(setting.get("q_mvar", item["q_mvar"])))
    for item in model["motors"]:
        setting = scenario.get("motors", {}).get(item["id"], {"in_service": False})
        index = where[item["id"]][1]
        _put(net, "motor", index, "in_service", bool(setting["in_service"]))
        _put(net, "motor", index, "loading_percent", float(setting.get("loading_percent", 100.0)))
    _set_capacitors(net, model, scenario)
    _set_branches(net, out_of_service)


def _set_capacitors(net: Any, model: Mapping[str, Any], scenario: Mapping[str, Any]) -> None:
    where = net.tr4_metadata["equipment_indices"]
    for item in model["capacitors"]:
        _put(net, "shunt", where[item["id"]][1], "in_service", bool(scenario.get("capacitors", {}).get(item["id"], False)))
