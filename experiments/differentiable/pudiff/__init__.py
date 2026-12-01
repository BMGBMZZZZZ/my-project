"""pudiff: a prototype of a differentiable power flow on pandapower networks.

    model = pudiff.from_pandapower(net)

    def losses(params):
        vm, va = model.solve(params)
        return model.results(params, vm, va)["losses_mw"]

    gradient = jax.grad(losses)(model.params)   # d losses / d every column of every element
"""

from .adjoint import NotConverged, Structure, solve, vjp
from .model import COLUMNS, Model, from_pandapower

__all__ = ["COLUMNS", "Model", "NotConverged", "Structure", "from_pandapower", "solve", "vjp"]
