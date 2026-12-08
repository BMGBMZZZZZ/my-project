"""The state that enters and leaves a solve (framework 9.3).

A solve is ``network + input state -> result + output state``. A scenario
scan starts every solve from the initial state; a time series would feed the
output state of one step into the next. Only the first use is implemented.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping


@dataclass(frozen=True)
class State:
    """Tap positions, capacitor steps, switch positions and reactive set-points of converters.

    ``switches`` holds every switch of the network model by its ID, the
    breakers of the earthing transformers included. A transformer that the
    model gives no breakers has two pseudo switches, ``"<id>:HV"`` and
    ``"<id>:LV"``, closed unless stated otherwise. ``converter_q`` holds the
    reactive power in Mvar a controller asked of a grid-connected storage
    converter; a converter it does not name runs at unity power factor.
    """

    taps: Mapping[str, int] = field(default_factory=dict)
    capacitors: Mapping[str, bool] = field(default_factory=dict)
    switches: Mapping[str, bool] = field(default_factory=dict)
    converter_q: Mapping[str, float] = field(default_factory=dict)

    def with_switches(self, changes: Mapping[str, bool]) -> "State":
        return State(dict(self.taps), dict(self.capacitors), {**self.switches, **changes}, dict(self.converter_q))

    def as_dict(self) -> dict:
        return {
            "taps": dict(sorted(self.taps.items())),
            "capacitors": dict(sorted(self.capacitors.items())),
            "switches": dict(sorted(self.switches.items())),
            "converter_q": dict(sorted(self.converter_q.items())),
        }
