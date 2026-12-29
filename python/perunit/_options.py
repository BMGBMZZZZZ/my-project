"""pandapower's options that perunit's functions do not have.

Scripts written for pandapower pass them, and so do its loops over
controllers and time steps. An option whose value says what perunit does
anyway is taken; any other value would change the result, so it is refused
by name and not ignored.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import numpy as np

LOOPS_OWN = frozenset((
    "run", "kwargs", "continue_on_divergence", "check_each_level", "progress_function", "start_step", "stop_step",
))
"""What pandapower's loops hand on to the function they call without meaning it."""

HOW_NOT_WHAT = frozenset((
    "numba", "lightsim2grid", "use_umfpack", "permc_spec", "tdpf_update_r_theta", "inverse_y",
    "recycle",  # which of its arrays pandapower keeps from the call before; perunit reads every table at every call
    "check_connectivity",  # always checked: buses without a supply take no part
))
"""How pandapower gets to its result, whatever their value."""

NETWORK = {
    "trafo_model": ("t", "transformers are modelled by the T equivalent circuit"),
    "trafo_loading": ("current", "the loading of a transformer is that of its current"),
    "switch_rx_ratio": (2, "the impedance of a closed bus-bus switch has R/X = 2"),
    "trafo3w_losses": ("hv", "where the open-loop losses of a three-winding transformer go is said by its column loss_side"),
    "calculate_voltage_angles": (
        True, 'voltage angles are always calculated, with the shifts of the transformers ("auto" is False in pandapower below 70 kV)',
    ),
    "voltage_depend_loads": (True, "loads follow the voltage by the shares they have; for constant power set const_z_p_percent and its like to zero"),
    "consider_line_temperature": (False, "the resistance of lines is not corrected for their temperature in a power flow"),
    "tdpf": (False, "the temperature of the lines is not calculated"),
    "tdpf_delay_s": (None, "the temperature of the lines is not calculated"),
    "enforce_p_lims": (False, "limits of active power are not enforced"),
    "distributed_slack": (False, "what the injections do not balance is supplied by the reference buses and not shared by weights over the network's slack"),
    "delta_q": (0, "a generator is beyond a reactive limit whatever the excess, without a tolerance"),
    "init_vm_pu": (None, 'init is "dc", "flat" or "continuation", a start from given magnitudes is not offered'),
    "init_va_degree": (None, 'init is "dc", "flat" or "continuation", a start from given angles is not offered'),
    "neglect_open_switch_branches": (False, "a line or transformer open at one end stays energised from the other"),
    "v_debug": (False, "the voltages of every iteration are not kept"),
    "run_control": (False, "controllers are not run by this function; pandapower.control.run_control(net, run=perunit.runpp) runs them with it"),
    "only_v_results": (
        False, "every result table is written. pandapower's time series asks for voltages only when it means to calculate the rest from "
        "its own internal arrays, which perunit does not have: pass it recycle=False",
    ),
}
"""For a power flow: the value that is taken, and what perunit does."""

SHORT_CIRCUIT = {
    "use_pre_fault_voltage": (False, "the voltage before the fault is the nominal one with the voltage factor c, as IEC 60909 has it"),
    "return_all_currents": (False, "branch results are written for a fault at one bus; run it per fault"),
}
"""For a short circuit."""


def take(function: str, known: Mapping[str, tuple[Any, str]], given: Mapping[str, Any]) -> None:
    """Check the options ``given`` to ``function`` that it does not have.

    Raises ``ValueError`` for a value that is not offered, and ``TypeError``
    for a name that pandapower does not have either.
    """
    for name, value in given.items():
        if name in LOOPS_OWN or name in HOW_NOT_WHAT:
            continue
        if name not in known:
            raise TypeError(f"{function}() got an unexpected keyword argument {name!r}")
        taken, instead = known[name]
        if isinstance(value, np.generic):
            value = value.item()
        if value is taken or (isinstance(value, (bool, int, float, str)) and value == taken):
            continue
        raise ValueError(f"perunit.{function} does not take {name}={value!r}: {instead}")
