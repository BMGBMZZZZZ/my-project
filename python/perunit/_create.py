"""Rows of the tables pandapower does not have (ADR-0010, ADR-0011)."""

from __future__ import annotations

import math
import numbers
from typing import Any

import numpy as np

from ._network import _DEFAULTS, _SCHEMA


def _number(name: str, value: Any) -> float:
    """``value`` if it is a number; text, a flag or nothing is none."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, numbers.Real):
        raise ValueError(f"{name} has to be a number, not {value!r}")
    return float(value)


def _flag(name: str, value: Any) -> bool:
    """``value`` if it is one of the two. ``bool("no")`` and ``bool(nan)`` are true."""
    if not isinstance(value, (bool, np.bool_)):
        raise ValueError(f"{name} has to be True or False, not {value!r}")
    return bool(value)


def _label(name: str, value: Any) -> int:
    """``value`` if it is a whole number."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, numbers.Integral):
        raise ValueError(f"{name} has to be an integer, not {value!r}")
    return int(value)


def _append(net: Any, name: str, row: dict[str, Any], index: int | None) -> int:
    """Adds ``row`` to the table ``name`` of our own, which is made if there
    is none. Returns the row label."""
    import pandas as pd

    table = net[name] if name in net else pd.DataFrame()
    if index is None:
        index = int(table.index.max()) + 1 if len(table) else 0
    elif _label("index", index) in table.index:
        raise ValueError(f"{name} {index} exists")
    types = {"float": float, "int": "int64", "bool": bool, "text": object}
    kinds = {column: types[kind] for column, kind, _ in _SCHEMA[name]}
    new = pd.DataFrame([row], index=pd.Index([int(index)], dtype="int64"), columns=list(kinds)).astype(kinds)
    if len(table):
        # a row beside others that leave columns out: they keep the default
        table = table.copy()
        for column in kinds:
            if column not in table.columns and column in _DEFAULTS[name]:
                table[column] = pd.Series(_DEFAULTS[name][column], index=table.index, dtype=kinds[column])
        new = pd.concat([table, new[[column for column in kinds if column in table.columns]]])
    net[name] = new
    return int(index)


def create_earthing(
    net: Any,
    element: int,
    element_type: str = "bus",
    *,
    r0_ohm: float = 0.0,
    x0_ohm: float | None = None,
    rn_ohm: float = 0.0,
    xn_ohm: float = 0.0,
    closed: bool = True,
    in_service: bool = True,
    side: str | None = None,
    name: str | None = None,
    index: int | None = None,
) -> int:
    """Adds a connection to earth to ``net.earthing``.

    pandapower has no place for it: an earthing transformer at a bus, the
    earthing of the neutral of a generator, or what lies between a neutral
    of a three-winding transformer and earth. A row is a path for
    zero-sequence current of ``Z0 + 3 ZN`` per phase and nothing else; a
    power flow and a three-phase fault are the same with it. The neutral of
    a two-winding transformer is earthed by its ``vector_group``,
    ``rn_ohm`` and ``xn_ohm``, as in pandapower. The table is made if there
    is none.

    A neutral that the ``vector_group`` of a three-winding transformer
    brings out (the ``n`` of ``YNynd``) is earthed directly as long as it has
    no row here. With a row it is earthed through ``rn_ohm`` and ``xn_ohm``,
    a coil or a resistor, and isolated while ``closed`` or ``in_service`` is
    ``False``: a transformer whose neutral is not earthed in the present
    state of the network is a row with ``closed=False``.

    pandapower's functions that renumber buses do not know the table, and
    ``element`` keeps the old number. Carry it over with the lookup they
    return::

        lookup = pandapower.toolbox.create_continuous_bus_index(net)
        at_buses = net.earthing.element_type == "bus"
        net.earthing.loc[at_buses, "element"] = net.earthing.element[at_buses].map(lookup)

    ``merge_nets`` gives what is in the second network new labels where the
    first has the same ones, and the rows of the second then name what is in
    the first::

        net, lookup = pandapower.toolbox.merge_nets(net1, net2, return_net2_reindex_lookup=True)
        for row, kind, element in net2.earthing[["element_type", "element"]].itertuples():
            row = lookup.get("earthing", {}).get(row, row)
            net.earthing.loc[row, "element"] = lookup.get(kind, {}).get(element, element)

    ``vn_kv``, the nominal voltage of the bus, is kept in the row to notice
    a forgotten one: ``calc_sc`` refuses a row whose bus has another. That
    does not catch two buses of the same voltage. ``select_subnet`` leaves
    the table out unless told to keep everything else.

    Parameters
    ----------
    net
        The pandapower network, changed in place.
    element
        The bus, the generator or the transformer: a row label of
        ``net.bus``, ``net.gen`` or ``net.trafo3w``.
    element_type
        ``"bus"`` for an earthing transformer connected to that bus,
        ``"gen"`` for the neutral of that generator, ``"trafo3w"`` for a
        neutral of that three-winding transformer.
    r0_ohm, x0_ohm
        Zero-sequence impedance per phase in ohm, of the earthing
        transformer or of the generator itself. The reactance has to be
        given, since it limits the current of an earth fault; 0 leaves it
        out, which the calculation warns of for a generator, whatever
        ``r0_ohm`` is: no machine has none. Not for a neutral of a
        three-winding transformer:
        ``net.trafo3w`` has it.
    rn_ohm, xn_ohm
        Impedance between the neutral and earth in ohm; counted three times
        per phase.
    closed
        Whether its disconnector is closed: the switching state.
    in_service
        Whether it is in service.
    side
        For ``"trafo3w"``: ``"hv"``, ``"mv"`` or ``"lv"``, the winding whose
        neutral it is.
    name
        A name.
    index
        The row label; the next free one if not given.

    Returns
    -------
    int
        The row label.

    Raises
    ------
    ValueError
        No such bus, generator or transformer, no ``x0_ohm`` for one of the
        first two, a row label that is taken or no integer, a value that is
        not a number, a flag that is neither ``True`` nor ``False``, a side
        where there is none or none where one is needed.
    """
    if element_type not in ("bus", "gen", "trafo3w"):
        raise ValueError(f'element_type has to be "bus", "gen" or "trafo3w", not {element_type!r}')
    if _label("element", element) not in net[element_type].index:
        raise ValueError(f"there is no {element_type} {element}")
    if x0_ohm is None:
        if element_type != "trafo3w":
            of = {"bus": "the earthing transformer", "gen": "the generator"}[element_type]
            raise ValueError(f"x0_ohm has to be given: the zero-sequence reactance per phase of {of} in ohm, 0 to leave it out")
        x0_ohm = 0.0
    ohms = {"r0_ohm": r0_ohm, "x0_ohm": x0_ohm, "rn_ohm": rn_ohm, "xn_ohm": xn_ohm}
    for column, value in ohms.items():
        if not math.isfinite(_number(column, value)):
            raise ValueError(f"{column} has to be a number, not {value!r}")
    if element_type == "trafo3w":
        if side not in ("hv", "mv", "lv"):
            raise ValueError(f'side has to be "hv", "mv" or "lv" for a neutral of a three-winding transformer, not {side!r}')
        if r0_ohm or x0_ohm:
            raise ValueError("the zero-sequence impedances of a three-winding transformer are in net.trafo3w, not in r0_ohm and x0_ohm")
    elif side is not None:
        raise ValueError('side is for a neutral of a three-winding transformer only (element_type="trafo3w")')
    bus = element if element_type == "bus" else net[element_type].at[element, f"{side}_bus" if side else "bus"]
    if bus not in net["bus"].index:
        raise ValueError(f"bus {bus} of {element_type} {element} does not exist")
    row = {
        "name": name,
        "element_type": element_type,
        "element": int(element),
        "side": side,
        "vn_kv": float(net["bus"].at[bus, "vn_kv"]),
        **{column: float(value) for column, value in ohms.items()},
        "closed": _flag("closed", closed),
        "in_service": _flag("in_service", in_service),
    }
    return _append(net, "earthing", row, index)


def create_converter(
    net: Any,
    element: int,
    element_type: str = "sgen",
    *,
    control: str,
    k: float,
    sn_mva: float = math.nan,
    r1_pu: float = 0.0,
    x1_pu: float = math.nan,
    x2_pu: float = math.nan,
    k_factor: float = math.nan,
    vm_support_pu: float = 0.9,
    angle_reference: str = "prefault",
    vm_block_pu: float = 0.0,
    in_service: bool = True,
    name: str | None = None,
    index: int | None = None,
) -> int:
    """Says in ``net.converter`` what a converter does during a fault.

    pandapower has no table for it. :func:`perunit.calc_fault` reads it: every storage and
    every static generator that is no asynchronous machine needs a row there,
    and an external grid or a generator with a row is a converter instead of
    a source with short-circuit data. Nothing else reads it: a power flow
    and :func:`perunit.calc_sc` are the same with it. The table is made if
    there is none.

    All values per unit are on the rated values of the converter: its
    nominal current is ``sn_mva / (sqrt(3) * vn_kv)`` with the nominal voltage
    of its bus, its nominal impedance ``vn_kv**2 / sn_mva``. Voltages are
    those at its bus: enter a unit transformer as a transformer.

    Two kinds of control:

    ``"grid_forming"``
        It holds the voltage from before the fault behind
        ``r1_pu + j x1_pu``, the output reactance or the virtual impedance
        of its control. Where its current would be above the limit, all of
        it is made smaller by one factor at the same angle, as if the
        reactance had grown.
    ``"grid_following"``
        It keeps its reactive current from before the fault and adds
        ``k_factor`` times what the positive-sequence voltage at its bus is
        below ``vm_support_pu``, at most the limit: the voltage support that
        grid codes ask for (``K1`` in GB/T 19964 and GB/T 44659.3, the
        k-factor of VDE-AR-N 4110 and 4120). The active current is what
        keeps the power, within what the reactive one leaves of the limit;
        at voltages below 0.01 per unit it is the one at 0.01.

    Parameters
    ----------
    net
        The pandapower network, changed in place.
    element, element_type
        The row label of the converter in ``net.sgen``, ``net.storage``,
        ``net.gen`` or ``net.ext_grid``, and which of these it is. The
        converter that forms an island is there as an external grid or as a
        generator with ``slack=True``.
    control
        ``"grid_forming"`` or ``"grid_following"``.
    k
        The largest current of a line that it can carry during the fault,
        as a multiple of its rated current: the value of the manufacturer
        for the time that is of interest, not the peak of the first
        milliseconds.
    sn_mva
        Its rated power. If not given, that of the element; an external grid
        has none.
    r1_pu, x1_pu
        For a grid-forming converter the impedance it holds the voltage
        behind. ``x1_pu`` has to be positive.
    x2_pu
        The reactance it shows to the negative sequence. If not given its
        control lets no negative-sequence current flow. A control that feeds
        in ``K2`` times the negative-sequence voltage, as codes that ask for
        support in unsymmetrical faults have it, is ``x2_pu = 1 / K2``.
    k_factor
        For a grid-following converter the reactive current it adds, per
        unit of its rated current and per unit of voltage; 0 for none.
    vm_support_pu
        For a grid-following converter the voltage below which it adds
        reactive current. One that was at a lower voltage before the fault
        starts from there, and so does every one whose row in the table has
        no value here.
    angle_reference
        For a grid-following converter what active and reactive refer to:
        ``"prefault"``, the voltage before the fault, or ``"terminal"``, that
        during the fault, as an ideal phase-locked loop has it. With the
        second there may be no solution near the fault, which is the loss of
        synchronism of such a converter. At a voltage of zero it has no angle
        to follow: that before the fault is taken, and a bolted fault at its
        bus has another current than one behind a tiny resistance
        (:func:`perunit.calc_fault` warns). Give ``vm_block_pu`` as well.
    vm_block_pu
        The positive-sequence voltage at its bus below which it stops
        feeding in; 0 for never. All converters that are below it stop at the
        same instant, and none starts again during the fault. One that
        follows the angle of its own voltage and finds none stops as well if
        its voltage without it is below this one.
    in_service
        Whether the row counts. An element whose row does not is one
        without.
    name
        A name.
    index
        The row label; the next free one if not given.

    Returns
    -------
    int
        The row label.

    Raises
    ------
    ValueError
        No such element, one that has a row already, a row label that is
        taken, or a value that cannot be.
    """
    if element_type not in ("sgen", "storage", "gen", "ext_grid"):
        raise ValueError(f'element_type has to be "sgen", "storage", "gen" or "ext_grid", not {element_type!r}')
    if _label("element", element) not in net[element_type].index:
        raise ValueError(f"there is no {element_type} {element}")
    if "converter" in net and len(net["converter"]) and in_service:
        table = net["converter"]
        same = (table["element_type"] == element_type) & (table["element"] == element)
        if "in_service" in table.columns:
            same &= table["in_service"].astype(bool)
        if same.any():
            raise ValueError(f"{element_type} {element} has a row in service in net.converter already: {table.index[same][0]}")
    if control not in ("grid_forming", "grid_following"):
        raise ValueError(f'control has to be "grid_forming" or "grid_following", not {control!r}')
    if angle_reference not in ("prefault", "terminal"):
        raise ValueError(f'angle_reference has to be "prefault" or "terminal", not {angle_reference!r}')
    needed = "x1_pu" if control == "grid_forming" else "k_factor"
    values = {
        "sn_mva": sn_mva,
        "k": k,
        "r1_pu": r1_pu,
        "x1_pu": x1_pu,
        "x2_pu": x2_pu,
        "k_factor": k_factor,
        "vm_support_pu": vm_support_pu,
        "vm_block_pu": vm_block_pu,
    }
    may_be_left_out = {"sn_mva", "x1_pu", "x2_pu", "k_factor"} - {needed}
    above_zero = {"sn_mva", "k", "x1_pu", "x2_pu"}
    for column, value in values.items():
        if math.isnan(_number(column, value)) and column in may_be_left_out:
            continue
        if not math.isfinite(value) or value < 0 or (value == 0 and column in above_zero):
            wanted = "positive" if column in above_zero else "zero or positive"
            raise ValueError(f"{column} has to be a {wanted} number" + (f" for {control}" if column == needed else "") + f", not {value!r}")
    if element_type == "ext_grid" and math.isnan(sn_mva):
        raise ValueError("sn_mva has to be given for an ext_grid, which has no rated power of its own")
    row = {
        "name": name,
        "element_type": element_type,
        "element": int(element),
        "control": control,
        **{column: float(value) for column, value in values.items()},
        "angle_reference": angle_reference,
        "in_service": _flag("in_service", in_service),
    }
    return _append(net, "converter", row, index)
