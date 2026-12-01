"""perunit: a power-system steady-state engine that reads pandapower networks.

Pre-alpha. What is here today is the Newton-Raphson kernel; see
:func:`perunit.newton_pf`.
"""

from ._native import SolverError, __version__
from ._kernel import NewtonResult, newton_pf

__all__ = ["NewtonResult", "SolverError", "__version__", "newton_pf"]
