"""The power flow as a PyTorch function with a hand-written derivative."""

from __future__ import annotations

import numpy as np
import torch

from . import adjoint


def power_flow(structure: adjoint.Structure, *, tolerance_pu: float = 1e-10, max_iterations: int = 30):
    """``f(g, b, p, q, vm_set, va_ref) -> (vm, va)`` on float64 tensors, for
    one network structure. Gradients flow to all six arguments."""

    class PowerFlow(torch.autograd.Function):
        @staticmethod
        def forward(ctx, g, b, p, q, vm_set, va_ref):
            args = [x.detach().cpu().numpy().astype(np.float64) for x in (g, b, p, q, vm_set, va_ref)]
            solution = adjoint.solve(structure, *args, tolerance_pu=tolerance_pu, max_iterations=max_iterations)
            ctx.solution, ctx.g, ctx.b = solution, args[0], args[1]
            return torch.from_numpy(np.abs(solution.v)), torch.from_numpy(np.angle(solution.v))

        @staticmethod
        def backward(ctx, vm_bar, va_bar):
            zero = np.zeros(structure.n)
            bars = adjoint.vjp(
                structure,
                ctx.g,
                ctx.b,
                ctx.solution,
                zero if vm_bar is None else vm_bar.detach().cpu().numpy(),
                zero if va_bar is None else va_bar.detach().cpu().numpy(),
            )
            return tuple(torch.from_numpy(np.ascontiguousarray(bar)) for bar in bars)

    return PowerFlow.apply
