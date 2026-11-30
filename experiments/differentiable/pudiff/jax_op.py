"""The power flow as a JAX function with a hand-written derivative."""

from __future__ import annotations

import jax
import jax.numpy as jnp
import numpy as np

from . import adjoint

jax.config.update("jax_enable_x64", True)


def power_flow(
    structure: adjoint.Structure,
    *,
    tolerance_pu: float = 1e-10,
    max_iterations: int = 30,
    start=None,
    warm_start: bool = False,
):
    """``f(g, b, p, q, vm_set, va_ref) -> (vm, va)`` for one network structure.

    Works under ``jax.grad`` and ``jax.jit``. Every solve starts from
    ``start`` (complex voltages; a flat start if not given). With
    ``warm_start`` it starts from the solution of the solve before instead,
    which suits an optimisation loop. The forward pass calls perunit's
    Newton kernel; the backward pass is one transposed linear solve. Both run
    on the host through ``jax.pure_callback``.
    """
    n = structure.n
    shape = jax.ShapeDtypeStruct((n,), np.float64)
    nnz = jax.ShapeDtypeStruct((len(structure.rows),), np.float64)
    cache: dict = {"start": start}

    def forward(g, b, p, q, vm_set, va_ref):
        args = [np.asarray(x, dtype=np.float64) for x in (g, b, p, q, vm_set, va_ref)]
        solution = adjoint.solve(
            structure, *args, tolerance_pu=tolerance_pu, max_iterations=max_iterations, start=cache.get("start")
        )
        if warm_start:
            cache["start"] = solution.v
        return np.abs(solution.v), np.angle(solution.v)

    def backward(g, b, vm, va, vm_bar, va_bar):
        g, b = np.asarray(g, dtype=np.float64), np.asarray(b, dtype=np.float64)
        solution = adjoint.Solution(np.asarray(vm) * np.exp(1j * np.asarray(va)), 0)
        return adjoint.vjp(structure, g, b, solution, np.asarray(vm_bar, dtype=np.float64), np.asarray(va_bar, dtype=np.float64))

    @jax.custom_vjp
    def f(g, b, p, q, vm_set, va_ref):
        return jax.pure_callback(forward, (shape, shape), g, b, p, q, vm_set, va_ref, vmap_method="sequential")

    def f_fwd(g, b, p, q, vm_set, va_ref):
        vm, va = f(g, b, p, q, vm_set, va_ref)
        return (vm, va), (g, b, vm, va)

    def f_bwd(residuals, cotangents):
        g, b, vm, va = residuals
        vm_bar, va_bar = cotangents
        return jax.pure_callback(
            backward, (nnz, nnz, shape, shape, shape, shape), g, b, vm, va, vm_bar, va_bar, vmap_method="sequential"
        )

    f.defvjp(f_fwd, f_bwd)
    return f


def _unused():  # keeps jnp imported for users of this module
    return jnp
