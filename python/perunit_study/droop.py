"""Active power by frequency droop in an island without a balancing node (framework 6.1 and 9.4, stage E6).

Off grid no source is a balancing node: the frequency is an unknown, and
every grid-forming source of an island moves its active power from its
set-point in proportion to the frequency deviation,

    P = P0 - (Pn / R) * (f - fn) / fn,

``R`` its droop and ``Pn`` its rated active power, held within its limits.
A source at a limit stays there and the others carry on along their droop.
Only active power is shared this way; voltages and reactive power keep the
rules of :mod:`perunit_study.solve`. The network is taken at rated
frequency: reactances and loads do not move with the frequency.

The kernel is not changed, and it solves with a balancing node. The
frequency is found around it: the sources of an island together have to
feed in what the power flow asks of them (demand and losses less the
sources that do not take part), :func:`share` splits that sum along the
droops, the case is solved again with the shares as set-points, and so on
until the balancing source of the power flow carries its own share. The
state then satisfies the droop of every source and the power-flow
equations, whichever source the power flow balanced with.

An island with one grid-forming source is the case of the balancing node:
the source carries what is asked and the frequency follows from its droop
alone. Its limit is not applied there (nobody could take the rest); the
source-capacity criterion judges it as before.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence


@dataclass(frozen=True)
class Unit:
    """A source on droop."""

    id: str
    p0_mw: float  # set-point: what it feeds in at rated frequency
    pn_mw: float  # the base of its droop
    droop: float  # frequency deviation in per unit that moves it by Pn
    p_min_mw: float
    p_max_mw: float

    @property
    def gain(self) -> float:
        """MW per unit of frequency deviation (per unit of the rated frequency)."""
        return self.pn_mw / self.droop

    def at(self, x: float) -> float:
        """Its power at the frequency deviation ``x`` (per unit), within its limits."""
        return min(max(self.p0_mw - self.gain * x, self.p_min_mw), self.p_max_mw)


@dataclass(frozen=True)
class Shares:
    x: float | None  # frequency deviation, per unit of the rated frequency; None if the sum cannot be met within the limits
    p_mw: dict[str, float]
    at_limit: tuple[str, ...]
    feasible: bool


def share(total_mw: float, units: Sequence[Unit]) -> Shares:
    """Split ``total_mw`` among the units along their droops: the frequency at which their powers add up to it.

    The sum of the units' powers falls with the frequency and is a straight
    line between the deviations at which a unit meets a limit, so the
    answer is exact: the segment that holds ``total_mw`` is found and
    interpolated. If all limits together cannot meet the sum, every unit is
    at the limit on that side and there is no frequency (``x`` is None).
    """
    if not units:
        raise ValueError("no unit to share among")
    low, high = sum(u.p_min_mw for u in units), sum(u.p_max_mw for u in units)
    span = max(1.0, abs(low), abs(high))
    if total_mw > high + 1e-12 * span or total_mw < low - 1e-12 * span:
        side = (lambda u: u.p_max_mw) if total_mw > high else (lambda u: u.p_min_mw)
        return Shares(None, {u.id: side(u) for u in units}, tuple(sorted(u.id for u in units)), False)
    total = min(max(total_mw, low), high)
    points = sorted({(u.p0_mw - limit) / u.gain for u in units for limit in (u.p_min_mw, u.p_max_mw)})
    summed = [sum(u.at(x) for u in units) for x in points]
    x = points[-1]
    for (x_a, s_a), (x_b, s_b) in zip(zip(points, summed), zip(points[1:], summed[1:])):
        if s_a >= total >= s_b:
            x = x_a if s_a == s_b else x_a + (x_b - x_a) * (s_a - total) / (s_a - s_b)
            break
    p = {u.id: u.at(x) for u in units}
    return Shares(x, p, tuple(sorted(u.id for u in units if _beyond(u, x))), True)


def _beyond(unit: Unit, x: float) -> bool:
    """Whether the droop line of a unit is at or beyond a limit at ``x``."""
    free = unit.p0_mw - unit.gain * x
    return free >= unit.p_max_mw or free <= unit.p_min_mw


def droop_of(source: str, config: Mapping[str, Any]) -> float:
    """The droop of a source, per unit: its own value if the configuration names it, else the common one."""
    rule = config["droop"]["droop_percent"]
    return float(rule.get("by_source", {}).get(source, rule["default"])) / 100.0


def unit(source: str, kind: str, item: Mapping[str, Any], p0_mw: float, config: Mapping[str, Any]) -> Unit:
    """The droop unit of a source of the network file, by the rules of the configuration."""
    sn = float(item["sn_mva"])
    rule = config["droop"]["p_limits"][kind]
    if rule == "plus_minus_sn":
        pn, low, high = sn, -sn, sn
    elif rule == "zero_to_sn_cos_phi":
        pn = sn * float(item["cos_phi"])
        low, high = 0.0, pn
    else:
        raise ValueError(f"unknown rule {rule!r} for the active limits of a {kind}")
    return Unit(source, float(p0_mw), pn, droop_of(source, config), low, high)


def deviation_hz(x: float | None, config: Mapping[str, Any]) -> float | None:
    return None if x is None else x * float(config["droop"]["rated_frequency_hz"])


def single(unit_: Unit, p_mw: float) -> float:
    """The frequency deviation, per unit, of an island whose one source carries ``p_mw``: its droop line, no limit."""
    return -(p_mw - unit_.p0_mw) / unit_.gain
