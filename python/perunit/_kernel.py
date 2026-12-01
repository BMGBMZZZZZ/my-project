"""Kernel-level entry points: power flow on an already assembled problem."""

from __future__ import annotations

from typing import Any, NamedTuple

import numpy as np

from . import _native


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
        Indices of the reference, PV and PQ buses. Together they must list
        every bus exactly once.
    tolerance_pu
        Stop when the infinity norm of the power mismatch, in per-unit, is
        below this. pandapower applies its ``tolerance_mva`` to the per-unit
        mismatch in the same way, so the same number means the same thing.
    max_iterations
        Maximum number of Newton steps.

    Raises
    ------
    ValueError
        If the inputs do not describe a valid problem.
    perunit.SolverError
        If the Jacobian is singular or the iteration diverges to non-finite
        values. Merely running out of iterations is not an error; check
        ``converged``.
    """
    if not hasattr(ybus, "tocsc"):
        raise TypeError("ybus must be a SciPy sparse matrix (an object with a tocsc() method)")
    csc = ybus.tocsc(copy=True)
    csc.sum_duplicates()
    csc.sort_indices()
    rows, cols = csc.shape
    if rows != cols:
        raise ValueError(f"ybus must be square, got {rows} x {cols}")

    def index(values: Any) -> np.ndarray:
        return np.ascontiguousarray(np.atleast_1d(values), dtype=np.int64)

    def cplx(values: Any) -> np.ndarray:
        return np.ascontiguousarray(values, dtype=np.complex128)

    v, converged, iterations, mismatch = _native.newton_pf(
        index(csc.indptr),
        index(csc.indices),
        cplx(csc.data),
        cplx(sbus),
        cplx(v0),
        index(ref),
        index(pv),
        index(pq),
        float(tolerance_pu),
        int(max_iterations),
    )
    return NewtonResult(v, converged, iterations, mismatch)
