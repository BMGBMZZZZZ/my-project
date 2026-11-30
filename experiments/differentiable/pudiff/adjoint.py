"""The implicit function behind a power flow, without any framework.

A power flow maps what is given (admittances, scheduled injections,
setpoints) to bus voltages by solving ``F(x, p) = 0``. Its derivative does
not need the iteration that found ``x``: one linear system with the
transposed Jacobian at the solution turns the sensitivities of a scalar with
respect to the voltages into its sensitivities with respect to everything
that was given (the adjoint method).

Here the forward solve is perunit's Newton kernel and the transposed solve
uses SciPy's sparse LU. The engine would use the factors the Newton iteration
already has (``NewtonSolver::linearize`` and
``SparseLu::solve_transpose_in_place``).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as spla

import perunit


class NotConverged(RuntimeError):
    """The power flow did not converge, so there is nothing to differentiate."""


@dataclass(frozen=True)
class Structure:
    """What does not change while parameters change: the pattern of the
    admittance matrix and the type of every bus."""

    n: int
    #: Row and column of every stored entry of the admittance matrix.
    rows: np.ndarray
    cols: np.ndarray
    ref: np.ndarray
    pv: np.ndarray
    pq: np.ndarray

    @property
    def angle_unknowns(self) -> np.ndarray:
        return np.concatenate([self.pv, self.pq])

    def ybus(self, g: np.ndarray, b: np.ndarray) -> sp.csc_matrix:
        return sp.csc_matrix((g + 1j * b, (self.rows, self.cols)), shape=(self.n, self.n))


@dataclass
class Solution:
    v: np.ndarray
    iterations: int
    #: Factors of the Jacobian at the solution, made when first needed.
    _lu: object = None


def solve(structure, g, b, p, q, vm_set, va_ref, *, tolerance_pu=1e-10, max_iterations=30, start=None) -> Solution:
    """Bus voltages for admittances ``g + jb`` (one value per stored entry),
    scheduled injections ``p + jq`` (per bus), voltage magnitudes ``vm_set``
    (per bus; used at reference and PV buses) and angles ``va_ref`` (per bus,
    radians; used at reference buses)."""
    s = structure
    v0 = np.ones(s.n, dtype=complex) if start is None else np.array(start, dtype=complex)
    held = np.concatenate([s.ref, s.pv])
    v0[held] = vm_set[held] * np.exp(1j * np.angle(v0[held]))
    v0[s.ref] = vm_set[s.ref] * np.exp(1j * va_ref[s.ref])
    out = perunit.newton_pf(
        s.ybus(g, b), p + 1j * q, v0, s.ref, s.pv, s.pq, tolerance_pu=tolerance_pu, max_iterations=max_iterations
    )
    if not out.converged:
        raise NotConverged(f"no convergence in {out.iterations} steps; mismatch {out.mismatch_pu:.2e} p.u.")
    return Solution(np.asarray(out.v), out.iterations)


def _ds_dv(ybus: sp.csc_matrix, v: np.ndarray):
    """Derivatives of the bus injections ``V conj(Y V)`` with respect to
    voltage angles and magnitudes (the textbook expressions)."""
    i = ybus @ v
    diag_v = sp.diags(v)
    diag_i = sp.diags(i)
    unit = sp.diags(v / np.abs(v))
    ds_dva = 1j * diag_v @ (diag_i - ybus @ diag_v).conj()
    ds_dvm = diag_v @ (ybus @ unit).conj() + diag_i.conj() @ unit
    return ds_dva.tocsc(), ds_dvm.tocsc()


def _factor(structure, g, b, solution):
    s = structure
    ds_dva, ds_dvm = _ds_dv(s.ybus(g, b), solution.v)
    if solution._lu is None:
        a, pq = s.angle_unknowns, s.pq
        jacobian = sp.bmat(
            [[ds_dva[a][:, a].real, ds_dvm[a][:, pq].real], [ds_dva[pq][:, a].imag, ds_dvm[pq][:, pq].imag]],
            format="csc",
        )
        solution._lu = spla.splu(jacobian)
    return ds_dva, ds_dvm


def vjp(structure, g, b, solution, vm_bar, va_bar):
    """Pulls sensitivities with respect to the voltages back to what was given.

    ``vm_bar`` and ``va_bar`` are the derivatives of some scalar with respect
    to the magnitude and the angle (radians) of every bus voltage. Returns
    its derivatives with respect to ``g``, ``b``, ``p``, ``q``, ``vm_set``
    and ``va_ref`` as passed to :func:`solve`. One transposed solve, whatever
    the number of parameters.
    """
    s, v = structure, solution.v
    ds_dva, ds_dvm = _factor(s, g, b, solution)
    a, pq = s.angle_unknowns, s.pq
    lam = solution._lu.solve(np.concatenate([va_bar[a], vm_bar[pq]]), trans="T")
    lam_p, lam_q = np.zeros(s.n), np.zeros(s.n)
    lam_p[a] = lam[: len(a)]
    lam_q[pq] = lam[len(a) :]

    # The equations are P_calc - p = 0 and Q_calc - q = 0.
    p_bar, q_bar = lam_p.copy(), lam_q.copy()
    # S_i depends on Y_ij through V_i conj(Y_ij V_j).
    w = v[s.rows] * np.conj(v[s.cols])
    g_bar = -(lam_p[s.rows] * w.real + lam_q[s.rows] * w.imag)
    b_bar = -(lam_p[s.rows] * w.imag - lam_q[s.rows] * w.real)
    # Voltages that are given enter the equations of all buses, and are outputs themselves.
    through_vm = -(ds_dvm.real.T @ lam_p + ds_dvm.imag.T @ lam_q)
    through_va = -(ds_dva.real.T @ lam_p + ds_dva.imag.T @ lam_q)
    vm_set_bar, va_ref_bar = np.zeros(s.n), np.zeros(s.n)
    held = np.concatenate([s.ref, s.pv])
    vm_set_bar[held] = vm_bar[held] + through_vm[held]
    va_ref_bar[s.ref] = va_bar[s.ref] + through_va[s.ref]
    return g_bar, b_bar, p_bar, q_bar, vm_set_bar, va_ref_bar
