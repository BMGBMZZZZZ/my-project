"""Random fault injection with ground truth.

Each fault class is a function ``(net, rng) -> info | None`` that breaks ``net``
in place and returns

  fault     one-line description of what was changed
  location  [(table, index, column)]: what a perfect diagnosis would name;
            index None means "the table as a whole"
  options   runpp options that belong to the fault (only ``flat_start``)
  accept    diagnostic codes that count as the right answer where no element
            is to blame (a network overloaded as a whole)

or None where the class does not apply to the network.

What is random is the element a fault hits. Its size is fixed per class, and
chosen large (x1000, /1000, a setpoint of 1.3 p.u., a shift of 30 degrees or
more): the classes measure whether a gross slip is found, not where detection
stops. ``SWEEPS`` varies the size for four classes to show that. Five classes
(all loads, all capacitances, no external grid, flat start) do not depend on
the draw at all. Several classes are expected to be missed.
"""

from __future__ import annotations

import zlib
from collections import Counter
from typing import Any

import networkx as nx
import numpy as np
import pandapower as pp
import pandapower.networks as pn
import pandapower.topology as top

NETWORKS = {
    "mv_oberrhein": pn.mv_oberrhein,
    "case118": pn.case118,
    "example_multivoltage": pn.example_multivoltage,
    "cigre_mv_der": lambda: pn.create_cigre_network_mv(with_der="pv_wind"),
    "case300": pn.case300,
    "case_illinois200": pn.case_illinois200,
    "case1354pegase": pn.case1354pegase,
}


def _live(table: Any) -> Any:
    return table[table.in_service.astype(bool)] if "in_service" in table.columns else table


def _pick(rng: np.random.Generator, index: Any) -> int | None:
    return int(index[rng.integers(len(index))]) if len(index) else None


def load_x1000(net, rng):
    rows = _live(net.load)
    i = _pick(rng, rows.index[rows.p_mw > 0])
    if i is None:
        return None
    net.load.loc[i, ["p_mw", "q_mvar"]] *= 1000.0
    return dict(fault=f"load {i}: p_mw and q_mvar x1000 (kW entered as MW)", location=[("load", i, "p_mw")])


def sgen_x1000(net, rng):
    rows = _live(net.sgen)
    scaling = rows.scaling if "scaling" in rows.columns else 1.0
    i = _pick(rng, rows.index[(rows.p_mw * scaling) > 0])
    if i is None:
        return None
    net.sgen.loc[i, ["p_mw", "q_mvar"]] *= 1000.0
    return dict(fault=f"sgen {i}: p_mw and q_mvar x1000", location=[("sgen", i, "p_mw")])


def gen_p_x1000(net, rng):
    rows = _live(net.gen)
    i = _pick(rng, rows.index[rows.p_mw > 0])
    if i is None:
        return None
    net.gen.loc[i, "p_mw"] *= 1000.0
    return dict(fault=f"gen {i}: p_mw x1000", location=[("gen", i, "p_mw")])


def load_x30(net, rng):
    rows = _live(net.load)
    i = _pick(rng, rows.index[rows.p_mw > 0])
    if i is None:
        return None
    net.load.loc[i, ["p_mw", "q_mvar"]] *= 30.0
    return dict(fault=f"load {i}: p_mw and q_mvar x30", location=[("load", i, "p_mw")])


def all_loads_x1000(net, rng):
    net.load[["p_mw", "q_mvar"]] *= 1000.0
    return dict(fault="all loads: p_mw and q_mvar x1000", location=[("load", None, "p_mw")], accept=["PU0241", "PU0401"])


def all_loads_x3(net, rng):
    net.load[["p_mw", "q_mvar"]] *= 3.0
    return dict(fault="all loads: p_mw and q_mvar x3", location=[("load", None, "p_mw")], accept=["PU0241", "PU0401"])


def load_pq_swapped(net, rng):
    rows = _live(net.load)
    i = _pick(rng, rows.index[(rows.p_mw > 0) & (rows.q_mvar != rows.p_mw)])
    if i is None:
        return None
    p, q = float(net.load.p_mw.at[i]), float(net.load.q_mvar.at[i])
    net.load.loc[i, "p_mw"], net.load.loc[i, "q_mvar"] = q, p
    return dict(fault=f"load {i}: p_mw and q_mvar swapped", location=[("load", i, "p_mw")])


def load_sign_flipped(net, rng):
    rows = _live(net.load)
    i = _pick(rng, rows.index[rows.p_mw > 0])
    if i is None:
        return None
    net.load.loc[i, "p_mw"] *= -1.0
    return dict(fault=f"load {i}: sign of p_mw flipped", location=[("load", i, "p_mw")])


def line_length_x1000(net, rng):
    i = _pick(rng, _live(net.line).index)
    if i is None:
        return None
    net.line.loc[i, "length_km"] *= 1000.0
    return dict(fault=f"line {i}: length_km x1000 (metres entered as km)", location=[("line", i, "length_km")])


def line_rx_x1000(net, rng):
    i = _pick(rng, _live(net.line).index)
    if i is None:
        return None
    net.line.loc[i, ["r_ohm_per_km", "x_ohm_per_km"]] *= 1000.0
    return dict(fault=f"line {i}: r and x x1000 (milliohm entered as ohm)", location=[("line", i, "r_ohm_per_km")])


def line_x_zero(net, rng):
    i = _pick(rng, _live(net.line).index)
    if i is None:
        return None
    net.line.loc[i, "x_ohm_per_km"] = 0.0
    return dict(fault=f"line {i}: x_ohm_per_km = 0", location=[("line", i, "x_ohm_per_km")])


def line_r_negative(net, rng):
    rows = _live(net.line)
    i = _pick(rng, rows.index[rows.r_ohm_per_km > 0])
    if i is None:
        return None
    net.line.loc[i, "r_ohm_per_km"] *= -1.0
    return dict(fault=f"line {i}: sign of r_ohm_per_km flipped", location=[("line", i, "r_ohm_per_km")])


def line_c_x1000_all(net, rng):
    if not (_live(net.line).c_nf_per_km > 0).any():
        return None
    net.line["c_nf_per_km"] *= 1000.0
    return dict(fault="all lines: c_nf_per_km x1000", location=[("line", None, "c_nf_per_km")])


def nan_value(net, rng):
    choices = [(t, c) for t, c in (("line", "r_ohm_per_km"), ("line", "length_km"), ("load", "p_mw"), ("trafo", "vk_percent"))
               if len(_live(net[t]))]
    table, column = choices[rng.integers(len(choices))]
    i = _pick(rng, _live(net[table]).index)
    net[table].loc[i, column] = np.nan
    return dict(fault=f"{table} {i}: {column} = NaN", location=[(table, i, column)])


def dangling_bus(net, rng):
    i = _pick(rng, _live(net.load).index)
    if i is None:
        return None
    net.load.loc[i, "bus"] = int(net.bus.index.max()) + 1000
    return dict(fault=f"load {i}: bus does not exist", location=[("load", i, "bus")])


def trafo_swapped(net, rng):
    i = _pick(rng, _live(net.trafo).index)
    if i is None:
        return None
    hv, lv = int(net.trafo.hv_bus.at[i]), int(net.trafo.lv_bus.at[i])
    if abs(net.bus.vn_kv.at[hv] / net.bus.vn_kv.at[lv] - 1.0) < 0.3:
        return None
    net.trafo.loc[i, "hv_bus"], net.trafo.loc[i, "lv_bus"] = lv, hv
    return dict(fault=f"trafo {i}: hv_bus and lv_bus swapped", location=[("trafo", i, "hv_bus")])


def trafo_shift(net, rng):
    i = _pick(rng, _live(net.trafo).index)
    if i is None:
        return None
    extra = float(rng.choice([30.0, 150.0, 180.0]))
    old = float(net.trafo.shift_degree.at[i])
    net.trafo.loc[i, "shift_degree"] = (old + extra) % 360.0
    return dict(fault=f"trafo {i}: shift_degree {old:g} -> {(old + extra) % 360.0:g}", location=[("trafo", i, "shift_degree")])


def trafo_sn_kva(net, rng):
    i = _pick(rng, _live(net.trafo).index)
    if i is None:
        return None
    net.trafo.loc[i, "sn_mva"] /= 1000.0
    return dict(fault=f"trafo {i}: sn_mva / 1000 (kVA entered as MVA)", location=[("trafo", i, "sn_mva")])


def trafo_vkr_gt_vk(net, rng):
    i = _pick(rng, _live(net.trafo).index)
    if i is None:
        return None
    net.trafo.loc[i, "vkr_percent"] = float(net.trafo.vk_percent.at[i]) * 1.5
    return dict(fault=f"trafo {i}: vkr_percent larger than vk_percent", location=[("trafo", i, "vkr_percent")])


def trafo_vk_pu(net, rng):
    i = _pick(rng, _live(net.trafo).index)
    if i is None:
        return None
    net.trafo.loc[i, ["vk_percent", "vkr_percent"]] /= 100.0
    return dict(fault=f"trafo {i}: vk_percent and vkr_percent / 100 (per unit entered as percent)",
                location=[("trafo", i, "vk_percent")])


def tap_beyond_range(net, rng):
    rows = _live(net.trafo)
    usable = rows.index[np.isfinite(rows.tap_max.astype(float)) & (rows.tap_step_percent.astype(float) > 0)]
    i = _pick(rng, usable)
    if i is None:
        return None
    net.trafo.loc[i, "tap_pos"] = float(net.trafo.tap_max.at[i]) + float(rng.integers(20, 50))
    return dict(fault=f"trafo {i}: tap_pos = {net.trafo.tap_pos.at[i]:g}, beyond tap_max = {net.trafo.tap_max.at[i]:g}",
                location=[("trafo", i, "tap_pos")])


def tap_side_flipped(net, rng):
    rows = _live(net.trafo)
    moved = rows.index[np.isfinite(rows.tap_pos.astype(float)) & (rows.tap_pos != rows.tap_neutral) & rows.tap_side.isin(["hv", "lv"])]
    i = _pick(rng, moved)
    if i is None:
        return None
    net.trafo.loc[i, "tap_side"] = "lv" if net.trafo.tap_side.at[i] == "hv" else "hv"
    return dict(fault=f"trafo {i}: tap changer moved to the other side", location=[("trafo", i, "tap_side")])


def island(net, rng):
    mg = top.create_nxgraph(net, respect_switches=True)
    simple = nx.Graph(mg)
    multiplicity = Counter(frozenset((u, v)) for u, v in mg.edges())
    supplied_from = set(_live(net.ext_grid).bus)
    load_buses = set(_live(net.load).bus)
    candidates = []
    for u, v in nx.bridges(simple):
        if multiplicity[frozenset((u, v))] != 1:
            continue
        key = next(iter(mg[u][v]))
        if isinstance(key, tuple) and key[0] == "line":
            candidates.append((u, v, int(key[1])))
    order = rng.permutation(len(candidates))
    for position in order[:40]:
        u, v, line = candidates[position]
        cut = simple.copy()
        cut.remove_edge(u, v)
        for side in (u, v):
            section = nx.node_connected_component(cut, side)
            if section & supplied_from or not section & load_buses:
                continue
            switches = net.switch.index[(net.switch.et == "l") & (net.switch.element == line) & net.switch.closed.astype(bool)]
            near = [("bus", int(bus)) for bus in section]
            if len(switches) and rng.random() < 0.5:
                s = int(switches[0])
                net.switch.loc[s, "closed"] = False
                return dict(fault=f"switch {s} opened: {len(section)} buses cut off", location=[("switch", s, "closed")], near=near)
            net.line.loc[line, "in_service"] = False
            return dict(fault=f"line {line} out of service: {len(section)} buses cut off", location=[("line", line, "in_service")],
                        near=near)
    return None


def no_ext_grid(net, rng):
    net.ext_grid["in_service"] = False
    return dict(fault="all external grids out of service", location=[("ext_grid", None, "in_service")])


def _controller(net, rng):
    tables = [t for t in ("gen", "ext_grid") if len(_live(net[t]))]
    table = tables[rng.integers(len(tables))]
    return table, _pick(rng, _live(net[table]).index)


def vm_in_kv(net, rng):
    table, i = _controller(net, rng)
    level = float(net.bus.vn_kv.at[net[table].bus.at[i]])
    if level < 2.0:
        return None
    net[table].loc[i, "vm_pu"] = float(net[table].vm_pu.at[i]) * level
    return dict(fault=f"{table} {i}: vm_pu = {net[table].vm_pu.at[i]:g} (kV entered as p.u.)", location=[(table, i, "vm_pu")])


def vm_far(net, rng):
    table, i = _controller(net, rng)
    net[table].loc[i, "vm_pu"] = float(rng.choice([1.3, 1.5, 0.6]))
    return dict(fault=f"{table} {i}: vm_pu = {net[table].vm_pu.at[i]:g}", location=[(table, i, "vm_pu")])


def two_setpoints(net, rng):
    table, i = _controller(net, rng)
    bus, vm = int(net[table].bus.at[i]), float(net[table].vm_pu.at[i])
    new = int(pp.create_gen(net, bus, p_mw=0.0, vm_pu=vm + 0.04))
    return dict(fault=f"second voltage controller at bus {bus}: gen {new} with vm_pu {vm + 0.04:g}, {table} {i} has {vm:g}",
                location=[("gen", new, "vm_pu"), (table, i, "vm_pu")])


def bus_vn_wrong(net, rng):
    ends = set(_live(net.line).from_bus) | set(_live(net.line).to_bus)
    ends -= set(net.trafo.hv_bus) | set(net.trafo.lv_bus) | set(net.ext_grid.bus) | set(net.gen.bus)
    i = _pick(rng, np.array(sorted(ends)))
    if i is None:
        return None
    old = float(net.bus.vn_kv.at[i])
    net.bus.loc[i, "vn_kv"] = 0.4 if old > 1.0 else 20.0
    return dict(fault=f"bus {i}: vn_kv {old:g} -> {net.bus.vn_kv.at[i]:g}", location=[("bus", i, "vn_kv")])


def switch_across_levels(net, rng):
    i = _pick(rng, _live(net.trafo).index)
    if i is None:
        return None
    new = int(pp.create_switch(net, int(net.trafo.hv_bus.at[i]), int(net.trafo.lv_bus.at[i]), et="b", closed=True))
    return dict(fault=f"closed bus-bus switch {new} across trafo {i}", location=[("switch", new, None)])


def flat_start(net, rng):
    shifts = _live(net.trafo).shift_degree.astype(float)
    if not len(shifts) or (shifts % 360.0).abs().max() < 30.0:
        return None
    return dict(fault='runpp(init="flat") on a network with phase-shifting transformers',
                location=[("trafo", None, "shift_degree")], options={"init": "flat"}, accept=["PU0303"])


CLASSES = {f.__name__: f for f in [
    load_x1000, sgen_x1000, gen_p_x1000, load_x30, all_loads_x1000, all_loads_x3, load_pq_swapped, load_sign_flipped,
    line_length_x1000, line_rx_x1000, line_x_zero, line_r_negative, line_c_x1000_all, nan_value, dangling_bus,
    trafo_swapped, trafo_shift, trafo_sn_kva, trafo_vkr_gt_vk, trafo_vk_pu, tap_beyond_range, tap_side_flipped,
    island, no_ext_grid, vm_in_kv, vm_far, two_setpoints, bus_vn_wrong, switch_across_levels, flat_start,
]}


# ---------------------------------------------------------------- the same faults at other sizes
def _sized_load(net, rng, factor):
    rows = _live(net.load)
    i = _pick(rng, rows.index[rows.p_mw > 0])
    net.load.loc[i, ["p_mw", "q_mvar"]] *= factor
    return dict(fault=f"load {i}: p_mw and q_mvar x{factor:g}", location=[("load", i, "p_mw")])


def _sized_length(net, rng, factor):
    i = _pick(rng, _live(net.line).index)
    net.line.loc[i, "length_km"] *= factor
    return dict(fault=f"line {i}: length_km x{factor:g}", location=[("line", i, "length_km")])


def _sized_setpoint(net, rng, value):
    table, i = _controller(net, rng)
    net[table].loc[i, "vm_pu"] = value
    return dict(fault=f"{table} {i}: vm_pu = {value:g}", location=[(table, i, "vm_pu")])


def _sized_shift(net, rng, degrees):
    i = _pick(rng, _live(net.trafo).index)
    net.trafo.loc[i, "shift_degree"] = (float(net.trafo.shift_degree.at[i]) + degrees) % 360.0
    return dict(fault=f"trafo {i}: shift_degree + {degrees:g}", location=[("trafo", i, "shift_degree")])


SWEEPS = {
    "load x": (_sized_load, [2, 5, 10, 30, 100, 300, 1000]),
    "line length x": (_sized_length, [2, 5, 10, 30, 100, 300, 1000]),
    "setpoint, p.u.": (_sized_setpoint, [1.08, 1.12, 1.16, 1.19, 1.22, 1.3, 1.5]),
    "transformer shift +, degrees": (_sized_shift, [5, 10, 15, 30, 150]),
}


def make_sized(network: str, sweep: str, size: float, draw: int) -> tuple[Any, dict[str, Any]]:
    """One fault of a sweep; the element depends on the draw only, so every size hits the same element."""
    net = NETWORKS[network]()
    rng = np.random.default_rng(zlib.crc32(f"{network}/{sweep}/{draw}".encode()))
    info = SWEEPS[sweep][0](net, rng, size)
    info.update(options={}, accept=[])
    return net, info


def make(network: str, klass: str, draw: int) -> tuple[Any, dict[str, Any] | None]:
    """The network with one fault of the class, drawn with a seed derived from the three arguments."""
    net = NETWORKS[network]()
    rng = np.random.default_rng(zlib.crc32(f"{network}/{klass}/{draw}".encode()))
    info = CLASSES[klass](net, rng)
    if info is not None:
        info.setdefault("options", {})
        info.setdefault("accept", [])
    return net, info
