"""Network-level entry point: a power flow on a pandapower network."""

from __future__ import annotations

from typing import Any

import numpy as np

from . import _native
from ._native import NetworkError, SolverError


class PowerFlowNotConverged(SolverError):
    """The Newton iteration did not reach the tolerance within the iteration limit."""


def runpp(net: Any, *, init: str = "dc", tolerance_mva: float = 1e-8, max_iteration: int = 10, negative_i0: str = "pandapower") -> None:
    """Run an AC power flow on a pandapower network.

    Reads the element tables of ``net``, solves, and writes pandapower's
    result tables (``net.res_bus``, ``net.res_line``, ...) back into it, as
    ``pandapower.runpp`` does. ``net.converged`` says whether it worked.

    What is covered: buses, lines, two-winding transformers with ratio tap
    changers, loads, static generators, generators, external grids and
    shunts, in one connected network. Anything else in the network raises
    :class:`NetworkError` with the name of the table or element; nothing is
    left out silently.

    Parameters
    ----------
    net
        A ``pandapowerNet``. Only its tables are read; no pandapower code runs.
    init
        ``"dc"`` (start from a DC power flow, pandapower's default) or
        ``"flat"``.
    tolerance_mva
        Stop when the largest power mismatch, in per-unit of ``net.sn_mva``,
        is below this. pandapower applies the number in the same way.
    max_iteration
        Largest number of Newton steps.
    negative_i0
        How a negative ``trafo.i0_percent`` is read. ``"pandapower"`` (the
        default): as pandapower does, the sign is not applied and the
        magnetising branch is inductive. ``"capacitive"``: as a capacitance,
        which is what older MATPOWER conversions meant by it (``case118``,
        ``case145`` and ``case300`` of pandapower's library carry such
        values). With the default, results can be compared with pandapower's.

    Raises
    ------
    NetworkError
        The network cannot be turned into a power-flow problem. A subclass of
        ``ValueError``.
    PowerFlowNotConverged
        The iteration did not converge. A subclass of :class:`SolverError`.
    SolverError
        The solver had to stop: a singular Jacobian, or non-finite values.
    """
    import pandas as pd

    if negative_i0 not in ("pandapower", "capacitive"):
        raise ValueError(f'negative_i0 has to be "pandapower" or "capacitive", not {negative_i0!r}')
    unsupported = []
    for name in _native.NOT_MODELLED:
        table = net[name] if name in net else None
        if isinstance(table, pd.DataFrame) and len(table):
            rows = int(table["in_service"].fillna(True).astype(bool).sum()) if "in_service" in table.columns else len(table)
            if rows:
                unsupported.append(f"{name} ({rows} {'row' if rows == 1 else 'rows'})")
    if unsupported:
        raise NetworkError("the network has elements that perunit does not model yet: " + ", ".join(unsupported))

    try:
        out = _native.run_network(_tables(net), float(net["f_hz"]), float(net["sn_mva"]), init, float(tolerance_mva), int(max_iteration), negative_i0 == "capacitive")
    except Exception:
        net["converged"] = False
        raise
    if not out["converged"]:
        net["converged"] = False
        raise PowerFlowNotConverged(
            f"the power flow did not converge within {max_iteration} Newton steps; "
            f"largest mismatch {out['mismatch_pu']:.3g} p.u."
        )
    for name, table in out["tables"].items():
        net[name] = pd.DataFrame(table["columns"], index=pd.Index(table["index"]))
    net["converged"] = True


def _tables(net: Any) -> dict[str, dict[str, Any]]:
    """The tables and columns perunit reads, as arrays of the types it expects."""
    import pandas as pd

    tables: dict[str, dict[str, Any]] = {}
    for name, columns in _native.schema().items():
        if name not in net:
            continue
        frame = net[name]
        if not pd.api.types.is_integer_dtype(frame.index.dtype):
            raise NetworkError(f"the row labels of table {name} are not integers")
        entry: dict[str, Any] = {"index": np.ascontiguousarray(frame.index.to_numpy(dtype=np.int64))}
        for column, kind, _required in columns:
            if column not in frame.columns:
                continue
            values = frame[column]
            if kind == "float":
                entry[column] = np.ascontiguousarray(pd.to_numeric(values, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan))
            elif kind == "text":
                entry[column] = [None if pd.isna(value) else str(value) for value in values]
            else:
                missing = values.isna()
                if missing.any():
                    raise NetworkError(f"{name}[{frame.index[missing.to_numpy()][0]}].{column} has no value")
                entry[column] = np.ascontiguousarray(values.to_numpy(dtype=np.int64 if kind == "int" else np.bool_))
        tables[name] = entry
    return tables
