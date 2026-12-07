"""One case: network + input state -> result + output state (framework 9.3).

This stage runs without any control loop: load Q by the P/Q ratio of the
network file, converters at unity power factor, capacitors and taps as the
input state says (out, and at the rated position, in a scan). Off grid, one
grid-forming source per island is the balancing node.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from . import interfaces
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
    scenario: dict[str, Any] = field(default_factory=dict)  # what was handed to the builder


def solve(
    network: NetworkModel,
    state: State,
    dispatch_mw: Mapping[str, float],
    contingency: Contingency = NO_EVENT,
    *,
    config: Mapping[str, Any],
    kernel: Kernel,
) -> tuple[Result, State]:
    """Solve one case and return the result and the state it ends in.

    ``dispatch_mw`` gives active power by element ID, generation positive and
    demand negative (the sign convention of the section tables). The output
    state holds the switch positions after the automatic actions; taps and
    capacitors come back as they went in, because nothing controls them yet.
    """
    if any(state.taps.get(t, 0) != 0 for t in state.taps):
        raise interfaces.refuse("oltc")
    if any(state.capacitors.values()) and config["solve"]["capacitors_in_service"] is False:
        raise interfaces.refuse("capacitor_switching")

    topology = analyse(network, state.switches, dispatch_mw, contingency, config)
    state_out = State(dict(state.taps), dict(state.capacitors), dict(topology.switches))
    result = Result(topology, solved=False, converged=False)
    scenario = _scenario(network, topology, state, dispatch_mw, config, result.served)
    result.scenario = scenario
    if topology.violations or not any(i.energized for i in topology.islands):
        return result, state_out

    net = kernel.realise(network.data, scenario, topology.out_of_service)
    result.solved = True
    result.converged = kernel.run_power_flow(net, **config["solve"]["power_flow"])
    if result.converged:
        _read(net, network, topology, scenario, result)
    return result, state_out


def _scenario(network: NetworkModel, topology: Topology, state: State, dispatch_mw: Mapping[str, float], config: Mapping[str, Any], served: dict[str, bool]) -> dict[str, Any]:
    """The builder's scenario for a topology: who is connected, and with what."""
    switches = topology.switches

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
    capacitors = {eq.id: bool(state.capacitors.get(eq.id, False)) and live(eq.id) for eq in network.of_kind("capacitor")}
    real = {sid: closed for sid, closed in switches.items() if sid in network.switch_items}
    return {"switches": real, "sources": sources, "loads": loads, "motors": motors, "capacitors": capacitors}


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
