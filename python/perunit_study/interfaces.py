"""What the framework plans and this stage does not deliver.

Each entry is the agreed place of a later stage (framework 9.2 and 9.4). It
is declared so that callers and configuration can refer to it, and it
refuses to run, by name, so that nothing is taken for computed.
"""

from __future__ import annotations

from typing import Any, Protocol

from .state import State

PLANNED = {
    "oltc": ("E3", "on-load tap changing of the main transformers (framework 6.3)"),
    "capacitor_switching": ("E3", "automatic capacitor switching (framework 6.2)"),
    "converter_reactive_modes": ("E3", "reactive-power modes of the converters (framework 6.1)"),
    "short_circuit_scan": ("E3", "Ik max scan, converters as current sources (framework 4.3, 7.1)"),
    "motor_start": ("E4", "static motor starting (framework 6.5)"),
    "minimum_mode_cover": ("E4", "smallest set of modes that covers the scenarios (framework 8.1)"),
    "dual_index": ("E4", "equal-weight coverage and weighted exposure hours (framework 5.4)"),
    "sensitivity_rerun": ("E5", "re-run per assumption (framework 11)"),
    "droop_power_flow": ("E6", "droop power flow off grid (framework 6.1)"),
    "voltage_stability_margin": ("E6", "static voltage stability margin (framework 5.2)"),
    "sequence_networks": ("K1", "positive, negative and zero sequence matrices (framework 9.2)"),
    "asymmetric_short_circuit": ("K2", "line-to-earth and line-to-line faults (framework 7.3)"),
    "converter_current_source": ("K4", "current-limited converters, iteration off grid (framework 7.2)"),
    "time_series": ("later", "time-series power flow: the output state of a step feeds the next (framework 9.3)"),
}


class NotInThisStage(NotImplementedError):
    """A planned part of the framework was asked for before its stage."""


def refuse(name: str) -> NotInThisStage:
    stage, what = PLANNED[name]
    return NotInThisStage(f"{name}: {what} belongs to stage {stage} and is not implemented")


class Controller(Protocol):
    """A control loop around the solve (E3): reads a result, proposes a state.

    ``step`` returns the state to solve next, or ``None`` once it has nothing
    to change. The solve function already takes and returns the state such a
    controller acts on.
    """

    def step(self, result: Any, state: State) -> State | None: ...


def _planned(name: str):
    def entry(*args: Any, **kwargs: Any):
        raise refuse(name)

    entry.__name__ = name
    entry.__doc__ = f"{PLANNED[name][1]}. Stage {PLANNED[name][0]}; raises :class:`NotInThisStage`."
    return entry


oltc = _planned("oltc")
capacitor_switching = _planned("capacitor_switching")
converter_reactive_modes = _planned("converter_reactive_modes")
short_circuit_scan = _planned("short_circuit_scan")
motor_start = _planned("motor_start")
minimum_mode_cover = _planned("minimum_mode_cover")
dual_index = _planned("dual_index")
sensitivity_rerun = _planned("sensitivity_rerun")
droop_power_flow = _planned("droop_power_flow")
voltage_stability_margin = _planned("voltage_stability_margin")
sequence_networks = _planned("sequence_networks")
asymmetric_short_circuit = _planned("asymmetric_short_circuit")
converter_current_source = _planned("converter_current_source")
time_series = _planned("time_series")
