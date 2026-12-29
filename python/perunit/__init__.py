"""perunit: a power-system steady-state engine that reads pandapower networks.

Pre-alpha. :func:`perunit.runpp` runs an AC power flow on a pandapower network
and writes pandapower's result tables, :func:`perunit.rundcpp` a DC power
flow, :func:`perunit.calc_sc` short circuits after IEC 60909-0;
:func:`perunit.newton_pf` is the solver kernel on an assembled problem.
:func:`perunit.create_earthing` adds what pandapower has no table for, and
:func:`perunit.schema` lists the tables and columns that are read.
"""

from ._native import NetworkError, SolverError, __version__
from ._kernel import NewtonResult, newton_pf
from ._network import PowerFlowNotConverged, calc_sc, rundcpp, runpp, schema
from ._create import create_earthing

__all__ = [
    "NetworkError",
    "NewtonResult",
    "PowerFlowNotConverged",
    "SolverError",
    "__version__",
    "calc_sc",
    "create_earthing",
    "newton_pf",
    "rundcpp",
    "runpp",
    "schema",
]
