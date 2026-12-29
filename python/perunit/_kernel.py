"""Kernel-level entry points: power flow on an already assembled problem."""

from __future__ import annotations

import math
import numbers
import operator
from typing import Any, NamedTuple

import numpy as np

from . import _native


def _positions(name: str, values: Any) -> np.ndarray:
    """A list of buses, as positions in ``ybus``."""
    given = np.atleast_1d(values)
    if not given.size:
        return np.zeros(0, dtype=np.int64)
    if given.dtype == bool:
        raise TypeError(f"{name} is a mask, which is not taken: give the positions of the buses, np.flatnonzero(mask)")
    try:
        if given.dtype.kind not in "iufO":
            raise TypeError
        out = np.array([operator.index(value) if given.dtype.kind == "O" else value for value in given.ravel()], dtype=np.int64)
        if not np.array_equal(out, given.ravel()):
            raise TypeError
    except (TypeError, ValueError, OverflowError):
        raise TypeError(f"{name} has to hold the positions of buses, whole numbers, not {values!r}") from None
    return out


class NewtonResult(NamedTuple):
    """Outcome of :func:`newton_pf`."""

    #: Complex bus voltages in per-unit. The last iterate if not converged.
    v: np.ndarray
    #: Whether the mismatch dropped below the tolerance.
    converged: bool
    #: Number of Newton steps taken.
    iterations: int
    #: Infinity norm of the power mismatch at ``v``, per-unit.
    mismatch_pu: float


def newton_pf(
    ybus: Any,
    sbus: Any,
    v0: Any,
    ref: Any,
    pv: Any,
    pq: Any,
    *,
    tolerance_pu: float = 1e-8,
    max_iterations: int = 10,
) -> NewtonResult:
    """Solve an AC power flow with Newton-Raphson on an assembled problem.

    The arguments are those of the classic ``newtonpf(Ybus, Sbus, V0, ref, pv,
    pq)`` kernel of MATPOWER, PYPOWER and pandapower, so the numbers pandapower
    builds internally can be passed straight in.

    Parameters
    ----------
    ybus
        Bus admittance matrix in per-unit, ``n x n``. Any SciPy sparse matrix
        (anything with a ``tocsc()`` method).
    sbus
        Scheduled net complex power injection per bus (generation minus load),
        per-unit, length ``n``.
    v0
        Start voltages, per-unit, length ``n``. They carry the setpoints: the
        value at reference buses is held, the magnitude at PV buses is held.
    ref, pv, pq
        Positions of the reference, PV and PQ buses, whole numbers from 0,
        not masks. Together they must list every bus exactly once.
    tolerance_pu
        Stop when the infinity norm of the power mismatch, in per-unit, is
        below this. pandapower applies its ``tolerance_mva`` to the per-unit
        mismatch in the same way, so the same number means the same thing.
    max_iterations
        Maximum number of Newton steps; 0 gives the mismatch at the start.

    Raises
    ------
    ValueError, TypeError
        If the inputs do not describe a valid problem.
    perunit.SolverError
        If the Jacobian is singular or the iteration diverges to non-finite
        values. Merely running out of iterations is not an error; check
        ``converged``.
    """
    if isinstance(tolerance_pu, (bool, np.bool_)) or not isinstance(tolerance_pu, numbers.Real):
        raise TypeError(f"tolerance_pu has to be a number, not {tolerance_pu!r}")
    if not (math.isfinite(tolerance_pu) and tolerance_pu > 0):
        raise ValueError(f"tolerance_pu has to be a positive number, not {tolerance_pu!r}")
    try:
        if isinstance(max_iterations, (bool, np.bool_)):
            raise TypeError
        max_iterations = operator.index(max_iterations)
    except TypeError:
        raise TypeError(f"max_iterations has to be an integer, not {max_iterations!r}") from None
    if max_iterations < 0:
        raise ValueError(f"max_iterations has to be zero or more, not {max_iterations}")
    if not hasattr(ybus, "tocsc"):
        raise TypeError("ybus must be a SciPy sparse matrix (an object with a tocsc() method)")
    csc = ybus.tocsc(copy=True)
    csc.sum_duplicates()
    csc.sort_indices()
    rows, cols = csc.shape
    if rows != cols:
        raise ValueError(f"ybus must be square, got {rows} x {cols}")

    def index(values: Any) -> np.ndarray:
        return np.ascontiguousarray(values, dtype=np.int64)

    def cplx(values: Any) -> np.ndarray:
        return np.ascontiguousarray(values, dtype=np.complex128)

    v, converged, iterations, mismatch = _native.newton_pf(
        index(csc.indptr),
        index(csc.indices),
        cplx(csc.data),
        cplx(sbus),
        cplx(v0),
        _positions("ref", ref),
        _positions("pv", pv),
        _positions("pq", pq),
        float(tolerance_pu),
        max_iterations,
    )
    return NewtonResult(v, converged, iterations, mismatch)
