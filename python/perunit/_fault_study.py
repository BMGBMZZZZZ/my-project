"""A study of faults in sequence components: the network as it behaves."""

from __future__ import annotations

import math
import numbers
import operator
from dataclasses import dataclass
from typing import Any, Mapping, Union

import numpy as np

from . import _native
from ._network import NetworkError, _base, _has, _refuse_what_is_not_modelled, _tables


def _number(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, numbers.Real) or not math.isfinite(value):
        raise TypeError(f"{name} has to be a finite number, not {value!r}")
    return float(value)


def _complex(name: str, value: Any) -> complex:
    if isinstance(value, bool) or not isinstance(value, numbers.Complex):
        raise TypeError(f"{name} has to be a number, not {value!r}")
    value = complex(value)
    if not (math.isfinite(value.real) and math.isfinite(value.imag)):
        raise TypeError(f"{name} has to be finite, not {value!r}")
    return value


@dataclass(frozen=True)
class Suppressed:
    """No negative-sequence current: the converter's control holds it at zero."""


@dataclass(frozen=True)
class NegativeAdmittance:
    """A negative-sequence admittance, per unit of the converter's rating.

    Its current is cut to ``share`` of the converter's limit; the positive
    sequence keeps what it leaves of the limit.
    """

    admittance: complex
    share: float


NegativeModel = Union[Suppressed, NegativeAdmittance]


@dataclass(frozen=True)
class GridForming:
    """A voltage behind an impedance, per unit of the converter's rating.

    The voltage is that of the other sources: ``c`` at the angle the network
    has at its bus without load. Above ``limit`` (in units of the rated
    current) its current keeps its angle and is cut to the limit.
    """

    impedance: complex
    limit: float
    negative: NegativeModel = Suppressed()


@dataclass(frozen=True)
class GridFollowing:
    """A current that follows the voltage at the converter's terminal.

    Below ``threshold`` (per unit) a reactive current of
    ``gain * (threshold - |V1|)`` times the rated current, lagging the
    voltage, at most ``limit``; the active current ``active`` (in units of
    the rated current; ``None`` for ``p_mw * scaling / sn_mva``) as far as
    the limit leaves room for it.
    """

    limit: float
    gain: float
    threshold: float
    active: float | None = None
    negative: NegativeModel = Suppressed()


@dataclass(frozen=True)
class CurrentSource:
    """A current of ``current`` times the rated current that does not follow
    the voltage, at ``angle_degree`` from the voltage of its bus without
    load (-90 for a reactive current that holds the voltage up)."""

    current: float
    angle_degree: float
    negative: NegativeModel = Suppressed()


ConverterModel = Union[GridForming, GridFollowing, CurrentSource]


@dataclass(frozen=True)
class Coil:
    """An arc-suppression coil that tracks the capacitance of its part of the
    network: ``detuning`` is ``(I_C - I_L) / I_C``, negative for a coil that
    overcompensates; ``damping`` the current through its resistance in units
    of the capacitive current."""

    detuning: float
    damping: float


def _spec(name: str, model: Any) -> tuple:
    if not isinstance(model, (GridForming, GridFollowing, CurrentSource)):
        raise TypeError(f"{name} has to be GridForming, GridFollowing or CurrentSource, not {model!r}")
    negative = model.negative
    if isinstance(negative, Suppressed):
        tail = ("suppressed", 0.0, 0.0, 0.0)
    elif isinstance(negative, NegativeAdmittance):
        y = _complex(f"{name}.negative.admittance", negative.admittance)
        tail = ("admittance", y.real, y.imag, _number(f"{name}.negative.share", negative.share))
    else:
        raise TypeError(f"{name}.negative has to be Suppressed() or NegativeAdmittance(...), not {negative!r}")
    if isinstance(model, GridForming):
        z = _complex(f"{name}.impedance", model.impedance)
        head = ("forming", z.real, z.imag, _number(f"{name}.limit", model.limit), math.nan)
    elif isinstance(model, GridFollowing):
        active = math.nan if model.active is None else _number(f"{name}.active", model.active)
        head = (
            "following",
            _number(f"{name}.limit", model.limit),
            _number(f"{name}.gain", model.gain),
            _number(f"{name}.threshold", model.threshold),
            active,
        )
    else:
        head = (
            "current",
            _number(f"{name}.current", model.current),
            _number(f"{name}.angle_degree", model.angle_degree),
            math.nan,
            math.nan,
        )
    return head + tail


def _labels(name: str, mapping: Any) -> list[tuple[int, Any]]:
    if mapping is None:
        return []
    if not isinstance(mapping, Mapping):
        raise TypeError(f"{name} has to be a mapping from row labels, not {mapping!r}")
    out = []
    for label, value in mapping.items():
        if isinstance(label, (bool, np.bool_)):
            raise TypeError(f"{name} has to be keyed by row labels, not {label!r}")
        out.append((operator.index(label), value))
    return out


_FAULTS = ("3ph", "2ph", "2phg", "1ph")


def fault_study(
    net: Any,
    bus: Any = None,
    *,
    fault: str = "1ph",
    case: str = "max",
    c: float | None = None,
    lv_tol_percent: int = 10,
    kt: bool = False,
    loads: bool = True,
    shunts: bool = False,
    converters: Mapping[int, ConverterModel] | None = None,
    default_converter: ConverterModel | None = None,
    earth_capacitance_nf: Mapping[int, float] | None = None,
    coils: Mapping[int, Coil] | None = None,
    r_fault_ohm: float = 0.0,
    x_fault_ohm: float = 0.0,
    tolerance: float = 1e-9,
    max_iterations: int = 2000,
) -> dict[str, Any]:
    """Faults in sequence components, with every source behind its own
    internal voltage: the network as it behaves (ADR-0009).

    Unlike :func:`calc_sc` (IEC 60909's equivalent voltage source at the
    fault), what feeds the fault are the sources themselves: external grids,
    generators (without ``K_G``), motors and asynchronous generators behind
    their impedances at ``c`` and the angle the network has at their bus
    without load (``va_degree`` of the external grids, carried through the
    phase shifts of transformers); full-size converters (static generators)
    by their model, cut to their current limits. Loads, the capacitances of
    the zero sequence and arc-suppression coils take part. There is no load
    flow before the fault: with loads, the voltages before it are those the
    internal voltages give them.

    A fault at every bus (or at ``bus``, one label or several), each on its
    own. A line-to-earth fault is in phase a; the other unbalanced faults
    are between phases b and c. The fault impedance is in every faulted
    phase.

    Parameters
    ----------
    fault
        ``"3ph"``, ``"2ph"`` (line to line), ``"2phg"`` (line to line to
        earth) or ``"1ph"`` (line to earth). For the last two the
        zero-sequence network is built: external grids by ``x0x``,
        ``r0x0``; lines by ``r0_ohm_per_km``, ``x0_ohm_per_km``,
        ``c0_nf_per_km``; two-winding transformers by vector group and
        neutral impedance, at their rating (not pandapower's conventions for
        ``ZNd`` and ``YNyn``); generators with isolated star points.
    case
        ``"max"`` or ``"min"``: which data the impedances are taken for
        (``s_sc_max_mva`` or ``s_sc_min_mva``, lines at 20 degrees Celsius
        or at ``endtemp_degree``), and IEC 60909's voltage factor if ``c``
        is not given. Which sources and loads are in service is the
        network's.
    c
        The voltage factor of every internal voltage, which is also in the
        impedance of external grids; ``None`` for IEC 60909's at the
        nominal voltage of each source's bus.
    kt
        Whether transformers take IEC 60909's correction factor ``K_T``,
        for both cases. It belongs to the method of the equivalent voltage
        source; ``False`` by default.
    loads, shunts
        Whether loads (at their power at nominal voltage, ``scaling``
        applied) and shunts take part, as admittances in the positive and
        negative sequence.
    converters
        Models of static generators by row label: :class:`GridForming`,
        :class:`GridFollowing`, :class:`CurrentSource`, with
        :class:`Suppressed` or :class:`NegativeAdmittance` for their
        negative sequence. Currents and impedances are in per unit of their
        ``sn_mva`` at the nominal voltage of their bus.
    default_converter
        The model of full-size converters not in ``converters``; without
        one, such a converter in service raises :class:`NetworkError`.
    earth_capacitance_nf
        Capacitances to earth at buses besides those of lines, in nF per
        phase, by bus label.
    coils
        Arc-suppression coils (:class:`Coil`) at the star point of
        two-winding transformers, by transformer label: the coil takes the
        place of the transformer's path to earth and is tuned to the
        capacitance of its part of the zero-sequence network.
    r_fault_ohm, x_fault_ohm
        The impedance of the fault, in every faulted phase.
    tolerance, max_iterations
        For the converters' currents: the largest change in per unit at
        which they count as converged, and the most evaluations per fault.

    Returns
    -------
    dict of DataFrames
        ``res_fault`` by fault bus: the currents into the fault by phase and
        by sequence, ``i0x3_a``, whether the converters converged.
        ``res_bus_fault`` by fault bus and bus: voltages by sequence, phase
        and between phases (per unit of the nominal voltage).
        ``res_line_fault``, ``res_trafo_fault`` by fault bus and branch: the
        currents into the branch at either end, by sequence and phase; a
        transformer's zero sequence includes its path to earth.
        ``res_sgen_fault`` by fault bus and converter: its currents and
        whether it runs at its limit. For ``"1ph"`` and ``"2phg"`` also
        ``res_bus_earth`` by bus: the capacitive current of its part of the
        zero-sequence network at nominal voltage, a coil's currents and the
        residual current, series impedances neglected.

    Not modelled, refused: storages, ward equivalents and DC lines in
    service; doubly-fed generators without a model; impedance elements that
    are not reciprocal; transformers in a loop whose phase shifts do not add
    up to a whole turn; for faults to earth three-winding transformers,
    impedance elements and the vector group ``Yzn``.

    Raises
    ------
    ValueError, TypeError
        An option has a value that is not offered.
    NetworkError
        The network cannot be compiled for the study; the message names the
        element and the column, or the option.
    SolverError
        The fault is in a part of a sequence network that nothing ties to
        the neutral (an unbalanced fault where nothing carries
        negative-sequence current), or a matrix is singular.
    """
    import pandas as pd

    if fault not in _FAULTS:
        raise ValueError(f"fault has to be one of {', '.join(map(repr, _FAULTS))}, not {fault!r}")
    if case not in ("max", "min"):
        raise ValueError(f'case has to be "max" or "min", not {case!r}')
    if lv_tol_percent not in (6, 10) or isinstance(lv_tol_percent, bool):
        raise ValueError(f"lv_tol_percent has to be 6 or 10, as IEC 60909 has it, not {lv_tol_percent!r}")
    for name, flag in (("kt", kt), ("loads", loads), ("shunts", shunts)):
        if not isinstance(flag, (bool, np.bool_)):
            raise TypeError(f"{name} has to be True or False, not {flag!r}")
    voltage_factor = None if c is None else _number("c", c)
    if voltage_factor is not None and voltage_factor <= 0:
        raise ValueError(f"c has to be positive, not {c!r}")
    for name, value in (("r_fault_ohm", r_fault_ohm), ("x_fault_ohm", x_fault_ohm)):
        if _number(name, value) < 0:
            raise ValueError(f"{name} has to be zero or positive, not {value!r}")
    if _number("tolerance", tolerance) <= 0:
        raise ValueError(f"tolerance has to be positive, not {tolerance!r}")
    if isinstance(max_iterations, bool) or operator.index(max_iterations) < 1:
        raise ValueError(f"max_iterations has to be a positive integer, not {max_iterations!r}")
    models = [(label, _spec(f"converters[{label}]", model)) for label, model in _labels("converters", converters)]
    default = None if default_converter is None else _spec("default_converter", default_converter)
    capacitances = [
        (label, _number(f"earth_capacitance_nf[{label}]", value))
        for label, value in _labels("earth_capacitance_nf", earth_capacitance_nf)
    ]
    tuned = []
    for label, coil in _labels("coils", coils):
        if not isinstance(coil, Coil):
            raise TypeError(f"coils[{label}] has to be a Coil, not {coil!r}")
        tuned.append((label, _number(f"coils[{label}].detuning", coil.detuning), _number(f"coils[{label}].damping", coil.damping)))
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
    _refuse_what_is_not_modelled(net)
    out = _native.run_fault_study(
        _tables(net),
        _base(net, "f_hz"),
        _base(net, "sn_mva"),
        fault,
        buses,
        case == "max",
        int(lv_tol_percent),
        voltage_factor,
        bool(kt),
        bool(loads),
        bool(shunts),
        models,
        default,
        capacitances,
        tuned,
        float(r_fault_ohm),
        float(x_fault_ohm),
        float(tolerance),
        int(max_iterations),
    )
    second = {
        "res_bus_fault": "bus",
        "res_line_fault": "line",
        "res_trafo_fault": "trafo",
        "res_sgen_fault": "sgen",
    }
    flags = ("converged", "limited")
    frames: dict[str, Any] = {}
    for name, table in out.items():
        frame = pd.DataFrame(table["columns"], index=pd.Index(table["index"]))
        for flag in flags:
            if flag in frame.columns:
                frame[flag] = frame[flag].map({1.0: True, 0.0: False}).astype("boolean")
        if name in second:
            keys = ["fault_bus", second[name]]
            frame[keys] = frame[keys].astype(np.int64)
            frame = frame.set_index(keys)
        elif name == "res_fault":
            frame.index.name = "bus"
            frame["iterations"] = frame["iterations"].astype("Int64")
        elif name == "res_bus_earth":
            frame.index.name = "bus"
            frame["part"] = frame["part"].astype("Int64")
        frames[name] = frame
    return frames
