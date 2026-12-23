"""Network-level entry point: a power flow on a pandapower network."""

from __future__ import annotations

import math
import numbers
import operator
from typing import Any

import numpy as np

from . import _native
from ._native import NetworkError, SolverError


class PowerFlowNotConverged(SolverError):
    """The Newton iteration did not reach the tolerance within the iteration limit."""


def runpp(
    net: Any,
    *,
    init: str = "dc",
    tolerance_mva: float = 1e-8,
    max_iteration: int | str = "auto",
    negative_i0: str = "capacitive",
    voltage_dependent_loads: str = "per_load",
    enforce_q_lims: bool = False,
    algorithm: str = "nr",
) -> None:
    """Run an AC power flow on a pandapower network.

    Reads the element tables of ``net``, solves, and writes pandapower's
    result tables (``net.res_bus``, ``net.res_line``, ...) back into it, as
    ``pandapower.runpp`` does. ``net.converged`` says whether it worked. If it
    did not, for whatever reason, the result tables are set to NaN, so that
    no result of an earlier run is left standing.

    What is covered: buses, switches, lines, two- and three-winding
    transformers with tap changers of pandapower's kinds (``"Ratio"``,
    ``"Symmetrical"``, ``"Ideal"``, a second tap changer, characteristic
    tables), impedances, loads with shares of constant power, current and
    impedance, static generators, storages, motors, generators with or
    without reactive limits, external grids, DC lines, shunts, wards and
    extended wards. Buses that no line or transformer joins to an external
    grid or a slack generator take no part, as in pandapower: their voltage
    is NaN. Anything else that takes part in pandapower's power flow raises
    :class:`NetworkError` with the name of the table or element: FACTS
    devices, asymmetric elements, a tap changer at a star point, options
    stored in ``net.user_pf_options``. Columns
    that pandapower's power flow does not read (names, geodata, types, cost
    data) are not read here either.

    Parameters
    ----------
    net
        A ``pandapowerNet``. Only its tables are read; no pandapower code runs.
    init
        ``"dc"``: start from a DC power flow. ``"flat"``: start from the
        setpoints and the reference angle. ``"continuation"``: raise all
        injections from nothing to their full value, each level starting
        from the solution of the one before; slower, and it arrives where a
        direct solve does not. If it does not arrive, the error says up to
        what share of the injections a solution was found; that is where
        this path ends, not a proof that no solution lies beyond it. ``"auto"``, pandapower's default,
        is taken as ``"dc"``, which is what pandapower makes of it when it
        calculates voltage angles.
    tolerance_mva
        Stop when the largest power mismatch, in per-unit of ``net.sn_mva``,
        is below this. pandapower applies the number in the same way.
    max_iteration
        Largest number of steps; ``"auto"`` is 10 for Newton's method and
        30 for the fast-decoupled one, as in pandapower.
    negative_i0
        How a negative ``trafo.i0_percent`` is read. ``"capacitive"`` (the
        default): as a capacitance, which is what older MATPOWER
        conversions meant by it (``case118``, ``case145`` and ``case300`` of
        pandapower's library carry such values). ``"pandapower"``: as
        pandapower does, the sign is not applied and the magnetising branch
        is inductive; use it to compare results with pandapower's. The two
        agree where no transformer has a negative value.

    voltage_dependent_loads
        To what the shares of a load that follow the voltage
        (``const_i_p_percent``, ``const_z_p_percent`` and those of Q) apply.
        ``"per_load"`` (the default): each load follows the voltage by its
        own shares and nothing else does. ``"pandapower"``: as pandapower
        does, per bus. The shares of the loads at a bus are averaged, each
        load counting the same whatever its size, and the average applies to
        everything of constant power at that bus: static generators,
        storages, motors and the constant power of wards follow the voltage
        with the loads, and the powers written for generators and external
        grids are those for the demand at rated voltage. Use it to compare
        results with pandapower's. The two agree where a load is alone at
        its bus and no generator is. Where the comparison does not hold:
        with ``enforce_q_lims``, once a generator at a bus with such loads
        is held at a limit (pandapower then applies the shares to the
        generator's own power); loads at buses joined by a switch; loads at
        buses without voltage, for which pandapower writes NaN.

    algorithm
        ``"nr"``: Newton's method. ``"nr_damped"``: the same with step
        control: a step that does not bring the mismatch down is halved
        until it does, which helps from a poor start or near the limit of
        the network and changes nothing where ``"nr"`` converges. ``"fdxb"`` and ``"fdbx"``: the
        fast-decoupled method in its two variants, which factorizes two
        constant matrices once and takes more, cheaper steps; ``"fdxb"`` is
        the usual one, ``"fdbx"`` suits networks with much resistance. All
        three stop at the same mismatch and give the same result within the
        tolerance.
    enforce_q_lims
        Whether reactive limits (``min_q_mvar``, ``max_q_mvar``) are kept.
        Generators and the ends of DC lines: a bus whose machines would have
        to exceed their limits together gives up its voltage setpoint, and
        they feed in the limit. Static generators: their reactive power is
        held within their limits. External grids and slack generators are
        not limited: something has to balance the network. A solve on the
        way that does not converge is followed by the next as long as
        machines exceed limits, as in pandapower. The reactive power written
        for a machine that is held is the one at the voltages found, within
        the tolerance of its limit. Capability curves
        (``net.q_capability_characteristic``) are not modelled and are
        refused.

    Raises
    ------
    NetworkError
        The network cannot be turned into a power-flow problem. A subclass of
        ``ValueError``.
    ValueError, TypeError
        An option has a value it cannot take. The network is left as it was.
    PowerFlowNotConverged
        The iteration did not converge. A subclass of :class:`SolverError`.
    SolverError
        The solver had to stop: a singular Jacobian, or non-finite values.
    """
    import pandas as pd

    if init == "auto":
        init = "dc"
    if init not in ("dc", "flat", "continuation"):
        raise ValueError(f'init has to be "dc", "flat", "continuation" or "auto", not {init!r}')
    if negative_i0 not in ("pandapower", "capacitive"):
        raise ValueError(f'negative_i0 has to be "pandapower" or "capacitive", not {negative_i0!r}')
    if voltage_dependent_loads not in ("pandapower", "per_load"):
        raise ValueError(f'voltage_dependent_loads has to be "pandapower" or "per_load", not {voltage_dependent_loads!r}')
    if isinstance(tolerance_mva, bool) or not isinstance(tolerance_mva, numbers.Real):
        raise TypeError(f"tolerance_mva has to be a number, not {tolerance_mva!r}")
    if not (math.isfinite(tolerance_mva) and tolerance_mva > 0):
        raise ValueError(f"tolerance_mva has to be a positive number, not {tolerance_mva!r}")
    if algorithm not in ("nr", "nr_damped", "fdxb", "fdbx"):
        raise ValueError(f'algorithm has to be "nr", "nr_damped", "fdxb" or "fdbx", not {algorithm!r}')
    if not isinstance(enforce_q_lims, (bool, np.bool_)):
        raise TypeError(f"enforce_q_lims has to be True or False, not {enforce_q_lims!r}")
    if algorithm != "nr" and enforce_q_lims:
        raise ValueError('reactive limits are enforced with algorithm="nr" only')
    if init == "continuation" and (enforce_q_lims or algorithm.startswith("fd")):
        raise ValueError('init="continuation" goes with Newton\'s method and without reactive limits')
    if isinstance(max_iteration, str) and max_iteration == "auto":
        max_iteration = 30 if algorithm.startswith("fd") else 10
    try:
        if isinstance(max_iteration, (bool, np.bool_)):
            raise TypeError
        max_iteration = operator.index(max_iteration)
    except TypeError:
        raise TypeError(f'max_iteration has to be an integer or "auto", not {max_iteration!r}') from None
    if not 1 <= max_iteration <= 1_000_000:
        raise ValueError(f"max_iteration has to be between 1 and 1000000, not {max_iteration}")

    try:
        _refuse_what_is_not_modelled(net, bool(enforce_q_lims))
        out = _native.run_network(
            _tables(net),
            _base(net, "f_hz"),
            _base(net, "sn_mva"),
            init,
            float(tolerance_mva),
            max_iteration,
            negative_i0 == "capacitive",
            voltage_dependent_loads == "pandapower",
            bool(enforce_q_lims),
            algorithm,
        )
        if not out["converged"] and init == "continuation":
            level = out["level"]
            raise PowerFlowNotConverged(
                "the power flow has no solution that a continuation in the load level reaches: "
                + (
                    "it is not solved even without any injections"
                    if level != level
                    else f"it is solved up to {100 * level:.1f} % of the scheduled injections and not beyond"
                )
            )
        if not out["converged"]:
            raise PowerFlowNotConverged(
                f"the power flow did not converge within {max_iteration} "
                f"{'fast-decoupled iterations' if algorithm.startswith('fd') else 'Newton steps'}; "
                f"largest mismatch {out['mismatch_pu']:.3g} p.u."
            )
    except Exception:
        _forget_results(net)
        raise
    for name, table in out["tables"].items():
        net[name] = pd.DataFrame(table["columns"], index=pd.Index(table["index"]))
    _blank_results_of_other_tables(net)
    net["converged"] = True


def rundcpp(net: Any, *, negative_i0: str = "capacitive") -> None:
    """Run a DC power flow on a pandapower network.

    The linear approximation of the power flow: voltage angles from active
    power and branch reactances, in one solve. Writes pandapower's result
    tables the way ``pandapower.rundcpp`` does: voltage magnitudes are the
    setpoints where there are any and 1 p.u. elsewhere, reactive power is NaN
    for what sits at a bus and zero for branches, branches have no losses,
    and loads, shunts and wards count with what they take at rated voltage.

    What is covered and what is refused is as for :func:`runpp`, and so is
    ``negative_i0``: the magnetising branch enters the reactance of a
    transformer, so the reading of a negative ``i0_percent`` changes the
    angles slightly (1e-4 degrees in case118).

    Raises
    ------
    ValueError
        An option has a value that is not offered.
    NetworkError
        The network cannot be turned into a power-flow problem.
    SolverError
        A part of the network has no path of finite reactance to a
        reference bus.
    """
    import pandas as pd

    if negative_i0 not in ("pandapower", "capacitive"):
        raise ValueError(f'negative_i0 has to be "pandapower" or "capacitive", not {negative_i0!r}')
    try:
        _refuse_what_is_not_modelled(net)
        tables = _native.run_dc(
            _tables(net), _base(net, "f_hz"), _base(net, "sn_mva"), negative_i0 == "capacitive"
        )
    except Exception:
        _forget_results(net)
        raise
    for name, table in tables.items():
        net[name] = pd.DataFrame(table["columns"], index=pd.Index(table["index"]))
    _blank_results_of_other_tables(net)
    net["converged"] = True


def _has(net: Any, name: str) -> bool:
    try:
        return name in net
    except TypeError:
        return False


def _base(net: Any, name: str) -> float:
    """``net.sn_mva`` or ``net.f_hz`` as a number."""
    if not _has(net, name):
        raise NetworkError(f"the network has no {name}")
    value = net[name]
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise NetworkError(f"the network's {name} is {value!r}, not a number")
    return float(value)


def _refuse_what_is_not_modelled(net: Any, enforce_q_lims: bool = False) -> None:
    import pandas as pd

    if not _has(net, "bus"):
        raise NetworkError("this is not a pandapower network: it has no bus table")
    unsupported = []
    for name in _native.NOT_MODELLED:
        table = net[name] if name in net else None
        if isinstance(table, pd.DataFrame) and len(table):
            rows = int(table["in_service"].fillna(True).astype(bool).sum()) if "in_service" in table.columns else len(table)
            if rows:
                unsupported.append(f"{name} ({rows} {'row' if rows == 1 else 'rows'})")
    if unsupported:
        raise NetworkError("the network has elements that perunit does not model yet: " + ", ".join(unsupported))
    curves = net["q_capability_characteristic"] if "q_capability_characteristic" in net else None
    if enforce_q_lims and isinstance(curves, pd.DataFrame) and len(curves):
        raise NetworkError(
            "net.q_capability_characteristic holds capability curves, from which pandapower takes reactive "
            "limits when they are enforced; perunit does not model them yet"
        )
    # Columns of older versions of the format that pandapower still acts on
    # and that have no place in perunit's tables.
    for name in ("trafo", "trafo3w"):
        table = net[name] if name in net else None
        if not isinstance(table, pd.DataFrame):
            continue

        def switched_on(column: str) -> bool:
            return column in table.columns and bool(table[column].fillna(False).astype(bool).any())

        if "tap_dependency_table" not in table.columns and switched_on("tap_dependent_impedance"):
            raise NetworkError(
                f"net.{name} uses tap_dependent_impedance with spline characteristics, the form before "
                "trafo_characteristic_table; pandapower still applies it and perunit does not read it"
            )
        if "tap_changer_type" not in table.columns and switched_on("tap_phase_shifter"):
            raise NetworkError(
                f"net.{name} has tap_phase_shifter and no tap_changer_type: the format of an older "
                "pandapower, which perunit does not read; convert the network with a current pandapower"
            )
    stored = net["user_pf_options"] if "user_pf_options" in net else None
    if stored:
        raise NetworkError(
            "net.user_pf_options stores power-flow options ("
            + ", ".join(sorted(map(str, stored)))
            + "), which pandapower.runpp would apply and perunit does not read; "
            "empty it and pass what perunit.runpp takes as arguments"
        )


def _forget_results(net: Any) -> None:
    """After a failure: no result of an earlier run is left standing."""
    import pandas as pd

    try:
        if not _has(net, "bus"):
            return  # not a network: nothing of ours to leave in it
        net["converged"] = False
        for name, element, columns in _native.result_schema():
            frame = net[element] if element in net else None
            if isinstance(frame, pd.DataFrame):
                net[name] = pd.DataFrame(np.nan, index=frame.index.copy(), columns=columns)
        _blank_results_of_other_tables(net)
    except Exception:  # the failure that brought us here is the one to report
        pass


def _blank_results_of_other_tables(net: Any) -> None:
    """Result tables of elements perunit does not model: pandapower left them
    there, and every row of such an element is out of service or we would not
    be here. They are set to NaN rather than left to look like results."""
    import pandas as pd

    for element in _native.NOT_MODELLED:
        name = f"res_{element}"
        result = net[name] if name in net else None
        frame = net[element] if element in net else None
        if isinstance(result, pd.DataFrame) and isinstance(frame, pd.DataFrame) and (len(result) or len(frame)):
            net[name] = pd.DataFrame(np.nan, index=frame.index.copy(), columns=result.columns)


def _tables(net: Any) -> dict[str, dict[str, Any]]:
    """The tables and columns perunit reads, as arrays of the types it expects.

    Values are converted only where nothing is lost: text in a numeric
    column, a fraction where a row label or a count belongs, text where a
    flag belongs are errors that name the column."""
    import pandas as pd

    tables: dict[str, dict[str, Any]] = {}
    for name, columns in _native.schema().items():
        if name not in net:
            continue
        frame = net[name]
        if not isinstance(frame, pd.DataFrame):
            raise NetworkError(f"net.{name} is not a table (a pandas DataFrame)")
        if not frame.columns.is_unique:
            raise NetworkError(f"table {name} has the column {frame.columns[frame.columns.duplicated()][0]!r} more than once")
        if not pd.api.types.is_integer_dtype(frame.index.dtype) or isinstance(frame.index, pd.MultiIndex):
            raise NetworkError(f"the row labels of table {name} are not integers")
        if len(frame) and int(frame.index.max()) > np.iinfo(np.int64).max:
            raise NetworkError(f"table {name} has a row label too large for a 64-bit integer")
        entry: dict[str, Any] = {"index": np.ascontiguousarray(frame.index.to_numpy(dtype=np.int64))}

        def shown(value: Any) -> str:
            return repr(value.item() if isinstance(value, np.generic) else value)

        def bad(column: str, mask: Any, problem: str) -> NetworkError:
            label = frame.index[np.asarray(mask, dtype=bool)][0]
            return NetworkError(f"{name}[{label}].{column} {problem}")

        for column, kind, required in columns:
            if column not in frame.columns:
                continue
            values = frame[column]
            # The usual case first: a column that already has the right type.
            dtype = values.dtype
            if isinstance(dtype, np.dtype):
                whole = dtype.kind == "i" or (dtype.kind == "u" and dtype.itemsize < 8)
                if (kind == "bool" and dtype.kind == "b") or (kind == "int" and whole):
                    entry[column] = np.ascontiguousarray(values.to_numpy(), dtype=np.bool_ if kind == "bool" else np.int64)
                    continue
                if kind == "float" and dtype.kind in "fiu":
                    entry[column] = np.ascontiguousarray(values.to_numpy(), dtype=np.float64)
                    continue
            if kind == "text":
                entry[column] = [None if pd.isna(value) else str(value) for value in values]
                continue
            if kind == "bool":
                missing = values.isna().to_numpy()
                if missing.any():
                    # a flag that decides whether an element counts has to be given
                    if required or column in ("in_service", "current_source"):
                        raise bad(column, missing, "has no value")
                    values = values.astype(object).where(~missing, False)  # a flag that is not given is off
                if values.dtype == object:
                    flags = values.map(lambda value: isinstance(value, (bool, np.bool_)))
                    if not flags.all():
                        raise bad(column, ~flags.to_numpy(), f"is {shown(values[~flags].iloc[0])}; the column holds True or False")
                elif not (pd.api.types.is_bool_dtype(values.dtype) or pd.api.types.is_numeric_dtype(values.dtype)):
                    raise NetworkError(f"column {name}.{column} holds {values.dtype}, not True or False")
                entry[column] = np.ascontiguousarray(values.to_numpy(dtype=np.bool_))
                continue
            # Only numbers are numbers: text that reads as one, dates and
            # categories are not converted.
            if values.dtype == object:
                text = values.map(lambda value: isinstance(value, (str, bytes)))
                if text.any():
                    raise bad(column, text.to_numpy(), f"is {shown(values[text].iloc[0])}, not a number")
            elif not pd.api.types.is_numeric_dtype(values.dtype):
                raise NetworkError(f"column {name}.{column} holds {values.dtype}, not numbers")
            numbers_ = pd.to_numeric(values, errors="coerce")
            lost = (numbers_.isna() & ~values.isna()).to_numpy()
            if lost.any() or pd.api.types.is_bool_dtype(values.dtype):
                mask = lost if lost.any() else np.ones(len(values), dtype=bool)
                raise bad(column, mask, f"is {shown(values[mask].iloc[0])}, not a number")
            array = numbers_.to_numpy(dtype=np.float64, na_value=np.nan)
            if kind == "float":
                entry[column] = np.ascontiguousarray(array)
                continue
            missing = np.isnan(array)
            if missing.any():
                raise bad(column, missing, "has no value")
            fraction = (array != np.floor(array)) | (np.abs(array) > 9.0e15)
            if fraction.any():
                raise bad(column, fraction, f"is {shown(values[fraction].iloc[0])}, not an integer")
            exact = values if pd.api.types.is_integer_dtype(values.dtype) else array
            entry[column] = np.ascontiguousarray(np.asarray(exact).astype(np.int64))
        tables[name] = entry
    return tables


_SC_TABLES = ("res_bus_sc", "res_line_sc", "res_trafo_sc", "res_trafo3w_sc", "res_earthing_sc", "res_bus_v_sc")


def calc_sc(
    net: Any,
    bus: Any = None,
    *,
    fault: str = "3ph",
    case: str = "max",
    lv_tol_percent: int = 10,
    topology: str = "auto",
    ip: bool = False,
    ith: bool = False,
    tk_s: float = 1.0,
    kappa_method: str = "C",
    r_fault_ohm: float = 0.0,
    x_fault_ohm: float = 0.0,
    branch_results: bool = False,
    kt_at_min: bool = False,
) -> None:
    """Short-circuit currents by IEC 60909-0:2016.

    The method of the equivalent voltage source at the fault location: a
    fault at every bus (or at ``bus``, one label or several), each on its
    own. Writes ``net.res_bus_sc`` as ``pandapower.shortcircuit.calc_sc``
    does: ``ikss_ka``, ``skss_mw``, ``ip_ka`` and ``ith_ka`` if asked for,
    ``rk_ohm``, ``xk_ohm``.

    What feeds a fault: external grids (``s_sc_max_mva``, ``rx_max`` or
    their ``_min``), generators (``vn_kv``, ``sn_mva``, ``xdss_pu``,
    ``rdss_ohm``, ``cos_phi``), motors, and static generators by their
    ``generator_type``: asynchronous ones through an impedance, full-size
    converters (the default) as sources of the current ``k`` times their
    rated current, for the highest currents only. Loads, shunts, line
    capacitances and ward equivalents are left out, as the standard
    prescribes for the positive-sequence system.

    Power station units. A generator whose ``power_station_trafo`` names a
    two-winding transformer forms a power station unit with it. The
    transformer has to be marked ``power_station_unit`` and its low-voltage
    side has to be at the bus of the generator; ``oltc`` of the transformer
    says whether it has an on-load tap changer. The standard corrects a
    unit by where the fault is, so a network with units is not one network:

    * For a fault at any bus but that of the unit's generator, generator
      and transformer both have the factor of the unit in place of ``K_G``
      and ``K_T``: ``K_S`` with an on-load tap changer, ``K_SO`` without
      one, which reads ``pg_percent`` of the generator and ``pt_percent``
      of the transformer (the position of an off-load tap that is
      permanently used, in percent; NaN or no column means none, and the
      tap changer's columns are not read for it).
    * For a fault at the bus of the unit's generator, that generator has
      ``K_G,S`` (``K_G,SO`` without an on-load tap changer), its
      transformer has no factor, and the voltage source at the fault is
      that of the generator's rated voltage, ``c vn_kv / sqrt(3)``,
      whatever the nominal voltage of the bus. Every other unit is as for
      a fault outside it. A generator at that bus that names no
      transformer has its ``K_G`` with that rated voltage in place of the
      nominal voltage of the bus, so that it feeds what it feeds into a
      fault at its terminals anywhere; a feeder or a motor there keeps
      the impedance it has anywhere (``docs/reports/G.md``, difference 8
      and open against the standard).

    The network is compiled and factorized once for all buses outside the
    units' generators and once more for every generator bus of a unit that
    is among the faulted buses; ``res_bus_sc`` has every row from the
    network of its own fault, and the branch tables of a fault are those
    of its network. All kinds of fault at a bus use the same network. In
    the zero sequence the leakage impedance of the unit transformer has the
    factor of the unit; what lies between its neutral and earth has none.
    For the lowest currents the factors keep ``c_max``, as ``K_G`` does. A
    transformer that is marked and that no generator in service names has
    no factor at all, as in pandapower. A fault in the auxiliaries of a
    unit, behind a transformer at the generator's bus, sees the network for
    faults outside the unit, as in pandapower; ``K_T,S`` and ``K_T,SO`` of
    the standard are not applied (``docs/reports/G.md``, open against the
    standard). Refused by name: a generator that names a transformer which
    does not exist, is not marked, is named by another generator in
    service or has its low-voltage side elsewhere; generators of units at
    one bus whose rated voltages differ; ``pt_percent`` not between -100
    and 100; rated values with which the factor of the unit is no number
    above zero, or with which the transformer has no usable impedance:
    its impedance with the factor, the reciprocal, or one of the two at
    the equivalent frequency of method C is not finite or is zero (in the
    unit of the tests, ``xdss_pu`` from about 3e153). The calculation is
    then refused whichever buses are asked for. A missing value in
    ``oltc`` is no tap changer (pandapower reads NaN as one). ``oltc``
    and ``pt_percent`` are read with every other column, in a power flow
    too: text in them is refused by name.

    Values of a unit that are absurd by less than that are not refused.
    They are calculated as the formulas say with what double precision
    leaves of it, as for any element whose impedance is many orders of
    magnitude from the others: in the unit of the tests the largest
    relative error of a result is 2e-9 with ``xdss_pu`` of 1e6 and 2e-5
    with 1e10; from 1e16 no digit is right, a peak current can come out
    infinite, and the calculation can end in the solver's refusal, which
    names no element (``docs/reports/G.md``, "Absurd values of a unit").

    Unbalanced faults (``fault`` other than ``"3ph"``) are calculated from
    the three sequence networks. The zero-sequence network is made of
    ``r0_ohm_per_km``, ``x0_ohm_per_km``, ``c0_nf_per_km`` of the lines (the
    capacitance counts: in a network with an isolated neutral a
    line-to-earth fault has the capacitive earth-fault current),
    ``vector_group``, ``vk0_percent``, ``vkr0_percent``, ``mag0_percent``,
    ``mag0_rx``, ``si0_hv_partial``, ``rn_ohm``, ``xn_ohm`` of the
    two-winding transformers, ``vector_group``, ``vk0_hv_percent``,
    ``vkr0_hv_percent`` and the same for ``mv`` and ``lv`` of the
    three-winding transformers, ``rft0_pu``, ``xft0_pu``, ``rtf0_pu``,
    ``xtf0_pu``, ``gf0_pu``, ``bf0_pu``, ``gt0_pu``, ``bt0_pu`` of the
    impedance elements, ``x0x_max``, ``r0x0_max`` (or ``_min``) of the
    external grids, where an infinite ``x0x`` is an isolated neutral, and
    the table ``net.earthing``, which pandapower does not have: earthing
    transformers at buses, what lies between the neutral of a generator and
    earth, and what lies between the neutral of a winding of a
    three-winding transformer and earth
    (``docs/adr/0010-extension-tables.md``). Data are asked for only where
    zero-sequence current can flow, and none of them for ``"2ph"``; what is
    missing is named, and nothing is taken from the positive sequence in
    its place: an impedance element needs all eight of its columns. A
    generator without a row in ``net.earthing`` has an isolated neutral.
    ``shift_degree`` of every transformer is read as well, and
    ``shift_mv_degree``, ``shift_lv_degree`` of a three-winding one: it
    decides which lines carry the current behind the transformer, and it
    is refused where it contradicts ``vector_group`` (the clock number if
    the group has one; a star against a delta turns by an odd multiple of
    30 degrees). Around every loop of the network the phase shifts have to
    add up to zero: transformers in parallel whose phase shifts differ are
    refused, and so is a line, an impedance element or a switch that
    closes such a loop. Transformers are at their rated ratio, as the
    standard has it; ``tap_pos`` is not read.

    A three-winding transformer is the star of its three zero-sequence
    impedances, which come from the short-circuit voltages of its three
    pairs of windings as the positive-sequence ones do, with the same
    ``K_T``. Each winding then does what its letters in ``vector_group``
    say (``"YNynd"``, or with clock numbers ``"YNyn0d5"``): an earthed
    star (``YN``) joins the star point to its bus, a delta joins the star
    point to earth, a star with an isolated neutral does nothing. All 27
    combinations follow from that; pandapower has 17 of them. There is no
    zero-sequence magnetising impedance, as in pandapower: a transformer
    without a delta winding whose zero-sequence current has no second
    earthed star to pass to is open, where a three-limb core would let
    some through. A row of ``net.earthing`` with ``element_type``
    ``"trafo3w"``, the transformer in ``element`` and ``side`` ``"hv"``,
    ``"mv"`` or ``"lv"`` puts ``rn_ohm``, ``xn_ohm`` between the neutral
    of that winding and earth, in ohm at that winding, or opens the
    neutral with ``closed=False``; the winding has to be an earthed star.
    Without a row the neutral is earthed as the vector group says. These
    rows are amendment 1 of ADR-0010.

    What the model assumes, where a result depends on it: the
    negative-sequence impedance of every machine is its positive-sequence
    one; the neutral impedance ``rn_ohm``, ``xn_ohm`` of a transformer in
    YNyn is at its high-voltage neutral (pandapower splits it between the
    sides), and with ``parallel`` above 1 it is one impedance for all
    units, as in pandapower; the zero sequences of parallel lines are not
    coupled. Where ``zero_path`` is 1 the current of a line-to-earth fault
    is what the admittances to earth of lines and impedance elements let
    through: in a network of lines the capacitive earth-fault current,
    with the voltage factor ``c`` of the method in it, and without the
    capacitance of anything that is neither a line nor an impedance
    element with ``gf0_pu``, ``bf0_pu``, ``gt0_pu``, ``bt0_pu``.

    ``res_bus_sc`` then holds, with pandapower's names, ``ikss_ka`` (the
    current of the faulted line, of two faulted lines the larger),
    ``rk_ohm``, ``xk_ohm`` and ``rk0_ohm``, ``xk0_ohm`` (for ``"2ph"``:
    ``skss_mw``), ``ip_ka`` and ``ith_ka`` if asked for; and of perunit's
    own ``ikss_a_ka``, ``ikss_b_ka``, ``ikss_c_ka``, the currents of the
    three lines into the fault, ``ikss_e_ka``, the current into earth
    (three times the zero-sequence current), and ``zero_path``: 0 where
    zero-sequence current has no way back from the bus, 1 where no neutral
    is earthed and it returns through the admittances to earth of lines
    and impedance elements only (the capacitances of an isolated network;
    of an impedance element also a conductance or an inductive
    susceptance), 2 where through an earthed neutral. A line-to-earth
    fault is in phase ``a``, a fault of two lines in ``b`` and ``c``.

    Parameters
    ----------
    fault
        ``"3ph"``; ``"1ph"``, a line to earth; ``"2ph"``, two lines;
        ``"2ph-g"``, two lines and earth, which pandapower does not offer.
    case
        ``"max"`` or ``"min"``: the highest or the lowest currents (voltage
        factor, conductor temperature ``endtemp_degree``, motors).
    lv_tol_percent
        6 or 10: the voltage tolerance of low-voltage systems, which decides
        their voltage factor.
    ip, ith, tk_s
        Whether the peak current and the thermal equivalent current for a
        fault of ``tk_s`` seconds are written. Both are those of a fault far
        from generators. The thermal current is the initial current times
        ``sqrt(m + 1)``, where ``m = (exp(2 x) - 1) / x`` with
        ``x = 2 f tk_s ln(kappa - 1)`` is the heat of the decaying
        aperiodic component, ``f`` the network's frequency and ``kappa``
        the factor of the peak current as ``topology`` and
        ``kappa_method`` find it, without the 1.15 and the limits of
        method B. The formula is followed up to a factor of 2, where
        ``m = 2``, and a factor above 2 (R/X below zero) is taken as 2:
        the thermal current is at most ``sqrt(3)`` times the initial
        current, whatever ``tk_s``. R/X is below zero also where the
        reactance at the fault is, behind a series capacitor that
        outweighs the reactance in front of it: ``sqrt(3)`` times the
        initial current is a convention there, neither the heat of that
        circuit nor a bound of it, and the thermal current steps by 73 %
        where the reactance at the fault changes its sign. pandapower
        3.5.6 writes the initial current above a factor of 1.99, uses
        the factor with the 1.15 under method B and 50 Hz whatever the
        network's frequency (docs/reports/M2S.md, differences 14, 15 and
        4).
    topology, kappa_method
        How the factor of the peak current is found: ``topology="radial"``
        from R/X at the fault; otherwise method ``"C"`` (the equivalent
        frequency) or ``"B"`` with ``topology="meshed"``: 1.15 times the
        factor of R/X at the fault, at most 1.8 at low voltage and 2.0
        above. The 1.15 and its limits are for the peak current only:
        ``ith_ka`` of method B is that of ``topology="radial"``. In a
        meshed network whose branches differ in R/X that is too low
        (R/X at the fault understates how slowly the aperiodic component
        decays there, which is what the 1.15 is for): by 7 % at 0.1 s
        and 1 % at 1 s for two feeders of R/X 0.05 and 1 at one bus.
        Method C, the default, is closer there and too low as well, by
        2.5 % and 0.4 % (docs/reports/M2S.md, difference 15).
        A doubly-fed generator gives its own factor (``sgen.kappa``) for
        a fault at its bus, for the peak current and for the heat, in
        every method.
    r_fault_ohm, x_fault_ohm
        The impedance of the fault itself, in every faulted line. For
        ``"2ph"`` the two lines are joined through twice the value: an arc
        of R ohm between them is ``r_fault_ohm = R / 2``. For ``"2ph-g"``
        it is in each of the two lines, with nothing between their joint
        and earth; an impedance in the path to earth cannot be given.
    kt_at_min
        Whether the impedance correction factor ``K_T`` of network
        transformers is applied to the lowest currents too. ``False`` (the
        default) is what pandapower does: ``K_T`` for the highest currents
        only. Whether IEC 60909-0:2016, 6.3.3, exempts the lowest currents
        has not been checked against the text of the standard; with ``True``
        the factor applies in both cases. It changes nothing for
        ``case="max"``.
    branch_results
        For a fault at one bus (``bus`` has to name it): what flows in every
        line and transformer during that fault, in ``res_line_sc``,
        ``res_trafo_sc`` and ``res_trafo3w_sc``. Voltages and powers are
        written only where every transformer has its nominal ratio: its
        rated voltages are to each other as the nominal voltages of its
        buses, whatever the voltage level. For
        faults at several buses pandapower writes, per branch and per
        column, the largest value over all faults, which mixes faults in
        one row; perunit does not: run it per fault.

        For an unbalanced fault the tables are perunit's own, since one
        current per end, as pandapower writes it, is that of no line behind
        a delta winding. Each end (``from``, ``to``; ``hv``, ``lv``; ``hv``,
        ``mv``, ``lv`` of a three-winding transformer) has
        ``ikss_a_.._ka``, ``ikss_b_.._ka``, ``ikss_c_.._ka``, the currents
        of its lines with the vector groups applied; ``ikss_e_.._ka``, three
        times the zero-sequence current (the residual current; at an earthed
        star winding the current in the neutral); ``ikss_1_.._ka`` and
        ``ikss_2_.._ka``, the positive- and negative-sequence currents;
        ``ikss_ka`` is the largest current of a line at any end.
        Every current has its angle beside it (``.._degree``). A current
        is counted into the branch at its end, and that of an earthing from
        the bus into earth, which is against ``3 I0`` at the fault; the angles are against the
        equivalent voltage source at the fault, the voltage to earth of
        phase ``a`` there, and the vector groups turn them elsewhere.
        ``res_earthing_sc`` has for every row of ``net.earthing`` the
        current through it into earth, ``ikss_e_ka``, ``ikss_e_degree``,
        and the voltage across what lies between neutral and earth,
        ``vm_n_kv``; for the neutral of a winding of a three-winding
        transformer that is three times the zero-sequence current of the
        winding. ``res_bus_v_sc`` has for every bus the voltages to
        earth of the three lines, ``vm_a_pu``, ``va_a_degree``, .., the
        zero-sequence voltage ``vm_0_pu`` (the displacement of the neutral;
        an open delta measures three times it) and the positive- and
        negative-sequence voltages, per unit of the nominal voltage to
        earth. They are the voltages of the method: before the fault every
        bus has the voltage factor of the faulted bus, and no load flows.
        Where zero-sequence current has no way back, the zero-sequence and
        line voltages are NaN; and as for three-phase faults voltages are
        written only where every transformer has its nominal ratio (its
        rated voltages are to each other as the nominal voltages of its
        buses).

    Not modelled in unbalanced faults: what converters feed in (static
    generators that are sources of current are left out, with a warning);
    an earthed zigzag at the low-voltage side of a two-winding transformer
    (refused); a zigzag or an auto-connected winding of a three-winding
    transformer (refused); the zero-sequence magnetising impedance of a
    three-winding transformer; the coupling of the zero sequences of
    parallel lines.

    Not modelled, refused: the superposition method
    (``use_pre_fault_voltage``); method B with ``topology="auto"``, which
    needs a search of paths.

    Differences from pandapower are listed in ``docs/reports/M2S.md``, for
    unbalanced faults in ``docs/reports/S.md``, for power station units in
    ``docs/reports/G.md``.

    Raises
    ------
    ValueError, TypeError
        An option has a value that is not offered.
    NetworkError
        The network cannot be compiled for a fault; the message names the
        element and the column.
    SolverError
        A part of the network has no path to anything that feeds a fault.
    """
    import pandas as pd

    if fault not in ("3ph", "1ph", "2ph", "2ph-g"):
        raise ValueError(f'fault has to be "3ph", "1ph", "2ph" or "2ph-g", not {fault!r}')
    if case not in ("max", "min"):
        raise ValueError(f'case has to be "max" or "min", not {case!r}')
    if lv_tol_percent not in (6, 10) or isinstance(lv_tol_percent, bool):
        raise ValueError(f"lv_tol_percent has to be 6 or 10, as IEC 60909 has it, not {lv_tol_percent!r}")
    if topology not in ("auto", "radial", "meshed"):
        raise ValueError(f'topology has to be "auto", "radial" or "meshed", not {topology!r}')
    if kappa_method not in ("B", "C"):
        raise ValueError(f'kappa_method has to be "B" or "C", not {kappa_method!r}')
    for name, flag in (("ip", ip), ("ith", ith), ("branch_results", branch_results), ("kt_at_min", kt_at_min)):
        if not isinstance(flag, (bool, np.bool_)):
            raise TypeError(f"{name} has to be True or False, not {flag!r}")
    for name, value, least in (("tk_s", tk_s, 0.0), ("r_fault_ohm", r_fault_ohm, None), ("x_fault_ohm", x_fault_ohm, None)):
        if isinstance(value, bool) or not isinstance(value, numbers.Real) or not math.isfinite(value):
            raise TypeError(f"{name} has to be a number, not {value!r}")
        if (least is not None and value <= least) or (least is None and value < 0):
            raise ValueError(f"{name} has to be {'positive' if least is not None else 'zero or positive'}, not {value!r}")
    if topology == "radial":
        peak = "radial"
    elif kappa_method == "C":
        peak = "c"
    elif topology == "meshed":
        peak = "meshed_b"
    else:
        raise NotImplementedError(
            'kappa_method="B" with topology="auto" searches the paths from every bus to every source, '
            'which perunit does not do; say topology="meshed" or "radial", or use kappa_method="C"'
        )
    if not _has(net, "bus"):
        raise NetworkError("this is not a pandapower network: it has no bus table")
    if bus is None:
        buses = [int(label) for label in net["bus"].index]
    else:
        labels = np.atleast_1d(bus).tolist()
        if any(isinstance(label, (bool, np.bool_)) for label in labels):
            raise TypeError(f"bus has to be a row label of net.bus or several, not {bus!r}")
        buses = [operator.index(label) for label in labels]
        unknown = [label for label in buses if label not in net["bus"].index]
        if unknown:
            raise ValueError(f"bus {unknown[0]} is not in net.bus")
    if branch_results and len(buses) != 1:
        raise NotImplementedError(
            "branch results are written for a fault at one bus: name it with bus=...; "
            "for several faults, run calc_sc for each"
        )
    if net.f_hz not in (50, 60) and (ip or ith) and peak == "c":
        raise ValueError("method C is defined for 50 and 60 Hz; the network has %r Hz" % (net.f_hz,))
    # No table of an earlier call stays, whatever happens now: they are
    # empty, as pandapower leaves them, until this call has written them.
    for name in _SC_TABLES:
        net[name] = pd.DataFrame()
    _refuse_what_is_not_modelled(net)
    arguments = (
        case == "max",
        int(lv_tol_percent),
        bool(kt_at_min),
        float(r_fault_ohm),
        float(x_fault_ohm),
        peak,
        bool(ip),
        float(tk_s) if ith else None,
        bool(branch_results),
    )
    base = (_tables(net), _base(net, "f_hz"), _base(net, "sn_mva"), buses)
    if fault == "3ph":
        out = _native.run_short_circuit(*base, *arguments)
    else:
        out = _native.run_unbalanced_short_circuit(*base, fault, *arguments)
    for name, table in out.items():
        net[name] = pd.DataFrame(table["columns"], index=pd.Index(table["index"]))
