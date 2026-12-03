"""perunit: a power-system steady-state engine that reads pandapower networks.

Pre-alpha. :func:`perunit.runpp` runs an AC power flow on a pandapower network
and writes pandapower's result tables, :func:`perunit.rundcpp` a DC power
flow; :func:`perunit.calc_sc` short-circuit currents by IEC 60909,
:func:`perunit.fault_study` faults with every source behind its own
voltage and converters by their models; :func:`perunit.newton_pf` is the
solver kernel on an assembled problem.
"""

from ._native import NetworkError, SolverError, __version__
from ._fault_study import (
    Coil,
    CurrentSource,
    GridFollowing,
    GridForming,
    NegativeAdmittance,
    Suppressed,
    fault_study,
)
from ._kernel import NewtonResult, newton_pf
from ._network import PowerFlowNotConverged, calc_sc, rundcpp, runpp

__all__ = [
    "Coil",
    "CurrentSource",
    "GridFollowing",
    "GridForming",
    "NegativeAdmittance",
    "NetworkError",
    "NewtonResult",
    "PowerFlowNotConverged",
    "SolverError",
    "Suppressed",
    "__version__",
    "calc_sc",
    "fault_study",
    "newton_pf",
    "rundcpp",
    "runpp",
]
