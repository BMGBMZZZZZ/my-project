"""Rows of the tables pandapower does not have (ADR-0010)."""

from __future__ import annotations

import math
from typing import Any

from ._network import _DEFAULTS, _SCHEMA


def create_earthing(
    net: Any,
    element: int,
    element_type: str = "bus",
    *,
    r0_ohm: float = 0.0,
    x0_ohm: float = 0.0,
    rn_ohm: float = 0.0,
    xn_ohm: float = 0.0,
    closed: bool = True,
    in_service: bool = True,
    name: str | None = None,
    index: int | None = None,
) -> int:
    """Adds a connection to earth to ``net.earthing``.

    pandapower has no table for it: an earthing transformer at a bus, or
    the earthing of the neutral of a generator. A row is a path for
    zero-sequence current of ``Z0 + 3 ZN`` per phase and nothing else; a
    power flow and a three-phase fault are the same with it. The neutral of
    a transformer of the network is earthed by its ``vector_group``,
    ``rn_ohm`` and ``xn_ohm``, as in pandapower. The table is made if there
    is none.

    pandapower's functions that renumber buses do not know the table, and
    ``element`` keeps the old number. Carry it over with the lookup they
    return::

        lookup = pandapower.toolbox.create_continuous_bus_index(net)
        at_buses = net.earthing.element_type == "bus"
        net.earthing.loc[at_buses, "element"] = net.earthing.element[at_buses].map(lookup)

    ``merge_nets`` renumbers the buses of the second network, and its rows
    then name buses of the first::

        net, lookup = pandapower.toolbox.merge_nets(net1, net2, return_net2_reindex_lookup=True)
        rows = list(lookup["earthing"].values())
        net.earthing.loc[rows, "element"] = net.earthing.element[rows].map(lookup["bus"])

    (rows of ``"gen"`` with ``lookup["gen"]``). ``vn_kv``, the nominal
    voltage of the bus, is kept in the row to notice a forgotten one:
    ``calc_sc`` refuses a row whose bus has another. That does not catch
    two buses of the same voltage. ``select_subnet`` leaves the table out
    unless told to keep everything else.

    Parameters
    ----------
    net
        The pandapower network, changed in place.
    element
        The bus or the generator: a row label of ``net.bus`` or ``net.gen``.
    element_type
        ``"bus"`` for an earthing transformer connected to that bus,
        ``"gen"`` for the neutral of that generator.
    r0_ohm, x0_ohm
        Zero-sequence impedance per phase in ohm, of the earthing
        transformer or of the generator itself.
    rn_ohm, xn_ohm
        Impedance between the neutral and earth in ohm; counted three times
        per phase.
    closed
        Whether its disconnector is closed: the switching state.
    in_service
        Whether it is in service.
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
        No such bus or generator, a row label that is taken, a value that
        is not a number.
    """
    import pandas as pd

    if element_type not in ("bus", "gen"):
        raise ValueError(f'element_type has to be "bus" or "gen", not {element_type!r}')
    if element not in net[element_type].index:
        raise ValueError(f"there is no {element_type} {element}")
    ohms = {"r0_ohm": r0_ohm, "x0_ohm": x0_ohm, "rn_ohm": rn_ohm, "xn_ohm": xn_ohm}
    for column, value in ohms.items():
        if not math.isfinite(value):
            raise ValueError(f"{column} has to be a number, not {value!r}")
    bus = element if element_type == "bus" else net["gen"].at[element, "bus"]
    row = {
        "name": name,
        "element_type": element_type,
        "element": int(element),
        "vn_kv": float(net["bus"].at[bus, "vn_kv"]),
        **{column: float(value) for column, value in ohms.items()},
        "closed": bool(closed),
        "in_service": bool(in_service),
    }
    table = net["earthing"] if "earthing" in net else pd.DataFrame()
    if index is None:
        index = int(table.index.max()) + 1 if len(table) else 0
    elif index in table.index:
        raise ValueError(f"earthing {index} exists")
    types = {"float": float, "int": "int64", "bool": bool, "text": object}
    kinds = {column: types[kind] for column, kind, _ in _SCHEMA["earthing"]}
    new = pd.DataFrame([row], index=pd.Index([int(index)], dtype="int64"), columns=list(kinds)).astype(kinds)
    if len(table):
        # a row beside others that leave columns out: they keep the default
        table = table.copy()
        for column in kinds:
            if column not in table.columns and column in _DEFAULTS["earthing"]:
                table[column] = pd.Series(_DEFAULTS["earthing"][column], index=table.index, dtype=kinds[column])
        new = pd.concat([table, new[[column for column in kinds if column in table.columns]]])
    net["earthing"] = new
    return int(index)
