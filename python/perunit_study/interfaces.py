"""What the framework plans and no stage so far delivers.

Each entry is the agreed place of a later stage (framework 9.2 and 9.4). It
is declared so that callers and configuration can refer to it, and it
refuses to run, by name, so that nothing is taken for computed.

Stages K1 and K2 (sequence networks, unbalanced faults) are in the engine
since 2026-12-18: ``Kernel.short_circuit(net, fault="1ph" | "2ph" | "2ph-g")``.
The study has not evaluated them.
"""

from __future__ import annotations

from typing import Any, Protocol

from .state import State

PLANNED = {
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
    changers) are of this kind. (The droop power flow of E6 is not one: it
    shares active power inside the solve, :mod:`perunit_study.droop`.)
    """

    def step(self, result: Any, state: State) -> State | None: ...


def _planned(name: str):
    def entry(*args: Any, **kwargs: Any):
        raise refuse(name)

    entry.__name__ = name
    entry.__doc__ = f"{PLANNED[name][1]}. Stage {PLANNED[name][0]}; raises :class:`NotInThisStage`."
    return entry


converter_current_source = _planned("converter_current_source")
time_series = _planned("time_series")
