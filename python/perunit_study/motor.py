"""Static motor starting by the equivalent impedance (framework 6.5).

1. The state before the start is solved, with the controls.
2. The starting motor becomes its locked-rotor impedance: the starting
   current multiple of the network file at the configured power factor.
3. Taps and capacitors stay where they were; the case is solved once more.
4. The 10 kV voltages are held against the motor-start limit.

Off grid the current of every converter is held against its limit as well; a
case over the limit is marked for a transient study and is not a pass.
"""

from __future__ import annotations

import math
from typing import Any, Mapping

from . import criteria
from .control import solve_with_controls
from .inputs import Mode, Scenario
from .kernel import Kernel
from .matrix import Cell, Verdict, cell_from_verdicts
from .model import NetworkModel
from .solve import Result, solve
from .state import State

REVIEW = "needs_transient_review"


def start_voltage(network: NetworkModel, result: Result, config: Mapping[str, Any]) -> Verdict:
    """The lowest 10 kV voltage during the start against the limit."""
    if not result.converged:
        return Verdict("motor_start_voltage", True, None, "no solution", evaluated=False)
    margin, who = math.inf, ""
    for level, band in config["voltage"]["motor_start"].items():
        for bus, vm in result.bus_vm_pu.items():
            if network.vn_kv[bus] == float(level) and bus not in network.grid_buses:
                m = (vm - 1.0) - band["lower"]
                if m < margin:
                    margin, who = m, f"{bus} {vm:.4f} p.u."
    if not who:
        return Verdict("motor_start_voltage", True, None, "no judged bus is energized", evaluated=False)
    return Verdict("motor_start_voltage", margin >= 0.0, margin, who)


def converter_current(network: NetworkModel, result: Result, config: Mapping[str, Any]) -> Verdict:
    """Off grid: the current of each converter against its limit (the multiple of the network file)."""
    if result.topology.pcc != "ISLAND":
        return Verdict("converter_current", True, None, "grid connected", evaluated=False)
    if not result.converged:
        return Verdict("converter_current", True, None, "no solution", evaluated=False)
    margin, who = math.inf, ""
    for source, (p, q) in result.source_pq.items():
        eq = network.equipment[source]
        if eq.kind not in ("bess", "pv"):
            continue
        limit = float(network.items[source]["sc_reference"]["current_multiple_pu"])
        current = math.hypot(p, q) / eq.sn_mva / result.bus_vm_pu[eq.bus]  # p.u. of the rated current
        m = (limit - current) / limit
        if m < margin:
            margin, who = m, f"{source} {current:.3f} p.u. of {limit} p.u."
    if not who:
        return Verdict("converter_current", True, None, "no converter in service", evaluated=False)
    return Verdict("converter_current", margin >= 0.0, margin, who if margin >= 0.0 else f"{REVIEW}: {who}")


def make_judge(network: NetworkModel, kernel: Kernel, config: Mapping[str, Any], motor_of: Mapping[str, str]):
    """The judge of the motor-start matrix; ``motor_of`` names the starting motor of each section."""

    def judge(scenario: Scenario, mode: Mode) -> Cell:
        motor = motor_of[scenario.section.id]
        state = network.initial_state(mode.switches, config=config)
        before, settled, _ = solve_with_controls(network, state, scenario.section.dispatch_mw, scenario.event, config=config, kernel=kernel, voltage_tier="normal")
        interlock = criteria.interlock(criteria.Case(network, before, config))
        record: dict[str, Any] = {"motor": motor, "vm_before_pu": None, "vm_during_pu": None, "taps": "", "capacitors_in": ""}
        if not before.converged:
            verdicts = [interlock, Verdict("power_flow", not before.solved, None, "state before the start: " + ("not solved" if not before.solved else "not converged"), evaluated=before.solved)]
            return cell_from_verdicts(verdicts, config["binding_order"], record)
        frozen = State(dict(settled.taps), dict(settled.capacitors), dict(state.switches), dict(settled.converter_q))  # taps, capacitors and converter set-points stay
        during, _ = solve(network, frozen, scenario.section.dispatch_mw, scenario.event, config=config, kernel=kernel, motor_start=motor)
        bus = network.equipment[motor].bus
        record.update({
            "vm_before_pu": before.bus_vm_pu.get(bus), "vm_during_pu": during.bus_vm_pu.get(bus),
            "taps": ";".join(f"{t}={settled.taps[t]}" for t in config["tap_control"]["transformers"] if settled.taps.get(t)),
            "capacitors_in": ";".join(sorted(c for c, on in settled.capacitors.items() if on and c in before.capacitors_available)),
        })
        energized = Verdict("motor_bus", bus in before.bus_vm_pu, None, "" if bus in before.bus_vm_pu else f"{bus} is not energized")
        verdicts = [
            interlock, energized,
            Verdict("power_flow", during.converged, None, "" if during.converged else "start: not converged"),
            start_voltage(network, during, config),
            converter_current(network, during, config),
        ]
        return cell_from_verdicts(verdicts, [*config["binding_order"], "motor_bus"], record)

    return judge
