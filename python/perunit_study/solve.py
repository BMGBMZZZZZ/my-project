"""One case: network + input state -> result + output state (framework 9.3).

One power flow, no control loop: load Q by the P/Q ratio of the network
file, capacitors and taps as the input state says. Off grid, one
grid-forming source per island is the balancing node; with
``controls.enabled`` the other storage converters of the island hold their
voltage within their reactive limits (framework 6.1), without it every
converter runs at unity power factor (the baseline of E2). The control loops
that change the state are in :mod:`perunit_study.control`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from .kernel import Kernel
from .model import NetworkModel
from .state import State
from .topology import NO_EVENT, Contingency, Topology, analyse


@dataclass
class Result:
    topology: Topology
    solved: bool  # a power flow was run
    converged: bool
    bus_vm_pu: dict[str, float] = field(default_factory=dict)  # energized model buses
    line_loading_percent: dict[str, float] = field(default_factory=dict)
    trafo_loading_percent: dict[str, float] = field(default_factory=dict)
    source_pq: dict[str, tuple[float, float]] = field(default_factory=dict)  # sources in service: (MW, Mvar), generation positive
    grid_pq: dict[str, tuple[float, float]] = field(default_factory=dict)  # import positive
    loss_mw: float | None = None
    served: dict[str, bool] = field(default_factory=dict)  # loads and motors with a demand: supplied or not
    scenario: dict[str, Any] = field(default_factory=dict)  # what was handed to the kernel
    capacitors_available: list[str] = field(default_factory=list)  # connected to an energized bus


def solve(
    network: NetworkModel,
    state: State,
    dispatch_mw: Mapping[str, float],
    contingency: Contingency = NO_EVENT,
    *,
    config: Mapping[str, Any],
    kernel: Kernel,
    motor_start: str | None = None,
) -> tuple[Result, State]:
    """Solve one case and return the result and the state it ends in.

    ``dispatch_mw`` gives active power by element ID, generation positive and
    demand negative (the sign convention of the section tables). The output
    state holds the switch positions after the automatic actions; taps and
    capacitors come back as they went in: this function controls nothing.
    ``motor_start`` names a motor that is replaced by its locked-rotor
    impedance (framework 6.5).
    """
    topology = analyse(network, state.switches, dispatch_mw, contingency, config)
    state_out = State(dict(state.taps), dict(state.capacitors), dict(topology.switches))
    result = Result(topology, solved=False, converged=False)
    scenario = _scenario(network, topology, state, dispatch_mw, config, result, motor_start)
    result.scenario = scenario
    if topology.violations or not any(i.energized for i in topology.islands):
        return result, state_out

    net = kernel.realise(network.data, scenario, topology.out_of_service)
    result.solved = True
    result.converged = kernel.run_power_flow(net, enforce_q_lims=bool(scenario["q_limits"]), **config["solve"]["power_flow"])
    if result.converged:
        _read(net, network, topology, scenario, result)
    return result, state_out


def _scenario(network: NetworkModel, topology: Topology, state: State, dispatch_mw: Mapping[str, float], config: Mapping[str, Any], result: Result, motor_start: str | None = None) -> dict[str, Any]:
    """The kernel's scenario for a topology: who is connected, and with what."""
    switches = topology.switches
    served = result.served
    hold_voltage = config["controls"]["enabled"] and config["controls"]["island_bess"] == "pv_with_q_limits"
    q_limits: dict[str, tuple[float, float]] = {}

    def live(item_id: str) -> bool:
        eq = network.equipment[item_id]
        return topology.energized(eq.bus) and (eq.switch is None or switches[eq.switch])

    references = {i.reference[1] for i in topology.islands if i.reference and i.reference[0] != "grid"}
    sources: dict[str, dict[str, Any]] = {}
    for eq in network.of_kind("generator", "bess", "pv"):
        p = float(dispatch_mw.get(eq.id, 0.0))
        vm = float(network.items[eq.id]["vm_pu_source"])
        if not live(eq.id):
            sources[eq.id] = {"mode": "off"}
        elif eq.id in references:
            sources[eq.id] = {"mode": "slack", "vm_pu": vm}
        elif eq.kind == "bess" and hold_voltage and (topology.island_of(eq.bus).reference or ("grid",))[0] != "grid":
            # a grid-forming converter beside the balancing one: it holds its voltage within its limits
            sources[eq.id] = {"mode": "pv", "p_mw": p, "vm_pu": vm}
            q_limits[eq.id] = (float(network.items[eq.id]["q_min_mvar_source"]), float(network.items[eq.id]["q_max_mvar_source"]))
        elif p == 0.0:
            sources[eq.id] = {"mode": "off"}
        elif eq.kind == "generator":
            sources[eq.id] = {"mode": "pv", "p_mw": p, "vm_pu": vm}  # config: non_slack_generator
        else:
            sources[eq.id] = {"mode": "pq", "p_mw": p, "q_mvar": 0.0}  # config: converter_cos_phi = 1

    loads: dict[str, dict[str, Any]] = {}
    for eq in network.of_kind("load"):
        item = network.items[eq.id]
        p = -float(dispatch_mw.get(eq.id, 0.0))
        if p < 0:
            raise ValueError(f"{eq.id}: a load cannot generate ({-p} MW)")
        on = live(eq.id)
        if p > 0:
            served[eq.id] = on
        loads[eq.id] = {"in_service": on, "p_mw": p, "q_mvar": p * item["q_mvar"] / item["p_mw"]}
    motors: dict[str, dict[str, Any]] = {}
    for eq in network.of_kind("motor"):
        item = network.items[eq.id]
        p = -float(dispatch_mw.get(eq.id, 0.0))
        if p < 0:
            raise ValueError(f"{eq.id}: a motor cannot generate ({-p} MW)")
        rated = item["pn_mech_mw"] / (item["efficiency_percent"] / 100.0)
        on = live(eq.id) and p > 0
        if p > 0:
            served[eq.id] = on
        motors[eq.id] = {"in_service": on, "loading_percent": 100.0 * p / rated}
    result.capacitors_available = [eq.id for eq in network.of_kind("capacitor") if live(eq.id)]
    capacitors = {eq.id: bool(state.capacitors.get(eq.id, False)) and live(eq.id) for eq in network.of_kind("capacitor")}
    motor_starts: dict[str, tuple[float, float]] = {}
    if motor_start is not None:
        item = network.items[motor_start]
        if motors[motor_start]["in_service"]:
            raise ValueError(f"{motor_start} is running in this dispatch; it cannot start")
        if live(motor_start):
            rule = config["motor_start"]
            s_start = float(item[rule["current_multiple"]]) * item["pn_mech_mw"] / (item["efficiency_percent"] / 100.0 * item["cos_phi"])
            pf = float(rule["power_factor"])
            motor_starts[motor_start] = (s_start * pf, s_start * (1.0 - pf * pf) ** 0.5)  # at rated voltage; constant impedance
    real = {sid: closed for sid, closed in switches.items() if sid in network.switch_items}
    changer = config["tap_control"]
    return {
        "switches": real, "sources": sources, "loads": loads, "motors": motors, "capacitors": capacitors,
        "taps": dict(state.taps),
        "tap_changer": {k: changer[k] for k in ("transformers", "side", "steps_each_side", "step_percent")},
        "q_limits": q_limits,
        "motor_starts": motor_starts,
    }


def _read(net: Any, network: NetworkModel, topology: Topology, scenario: Mapping[str, Any], result: Result) -> None:
    meta = net.tr4_metadata
    vm = net.res_bus["vm_pu"]
    for bus, index in meta["ac_bus_indices"].items():
        if topology.energized(bus):
            result.bus_vm_pu[bus] = float(vm.at[index])
    loss = 0.0
    for asset, (table, index) in meta["equipment_indices"].items():
        if table in ("line", "trafo"):
            loading = float(net[f"res_{table}"].at[index, "loading_percent"])
            if loading == loading:  # not NaN: the branch carries current
                target = result.line_loading_percent if table == "line" else result.trafo_loading_percent
                target[asset] = loading
                loss += float(net[f"res_{table}"].at[index, "pl_mw"])
        elif table == "ext_grid":
            if bool(net.ext_grid.at[index, "in_service"]):
                result.grid_pq[asset] = (float(net.res_ext_grid.at[index, "p_mw"]), float(net.res_ext_grid.at[index, "q_mvar"]))
        elif table in ("gen", "sgen") and scenario["sources"][asset]["mode"] != "off":
            res = net[f"res_{table}"]
            result.source_pq[asset] = (float(res.at[index, "p_mw"]), float(res.at[index, "q_mvar"]))
    result.loss_mw = loss
