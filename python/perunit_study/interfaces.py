"""What the framework plans and no stage so far delivers.

Each entry is the agreed place of a later stage (framework 9.2 and 9.4). It
is declared so that callers and configuration can refer to it, and it
refuses to run, by name, so that nothing is taken for computed.
"""

from __future__ import annotations

from typing import Any, Protocol

from .state import State

PLANNED = {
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
    """A control loop around the solve: reads a result, proposes a state.

    ``step`` returns the state to solve next, or ``None`` once it has nothing
    to change. The loops of :mod:`perunit_study.control` (capacitors, tap
    changers) are of this kind; a further one, a droop power flow for
    instance, takes the same place.
    """

    def step(self, result: Any, state: State) -> State | None: ...


def _planned(name: str):
    def entry(*args: Any, **kwargs: Any):
        raise refuse(name)

    entry.__name__ = name
    entry.__doc__ = f"{PLANNED[name][1]}. Stage {PLANNED[name][0]}; raises :class:`NotInThisStage`."
    return entry


sensitivity_rerun = _planned("sensitivity_rerun")
droop_power_flow = _planned("droop_power_flow")
voltage_stability_margin = _planned("voltage_stability_margin")
sequence_networks = _planned("sequence_networks")
asymmetric_short_circuit = _planned("asymmetric_short_circuit")
converter_current_source = _planned("converter_current_source")
time_series = _planned("time_series")
