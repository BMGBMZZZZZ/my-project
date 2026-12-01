"""Scenario networks for characterising pandapower.diagnostic (pandapower 3.5.6).

Every scenario is a function returning (net, info) where info is a dict with
  base      : name of the healthy base network
  fault     : one-line description of the injected fault ("" for healthy nets)
  location  : list of (table, index, column) triples that a perfect diagnosis would name

Own code written for this investigation; nothing copied from pandapower.
"""
from __future__ import annotations

import numpy as np
import pandapower as pp
import pandapower.networks as pn


def _line_between(net, a, b):
    m = ((net.line.from_bus == a) & (net.line.to_bus == b)) | ((net.line.from_bus == b) & (net.line.to_bus == a))
    return list(net.line.index[m])


# ----------------------------------------------------------------------------- healthy
def case118_ok():
    return pn.case118(), dict(base="case118", fault="", location=[])


def oberrhein_ok():
    return pn.mv_oberrhein(), dict(base="mv_oberrhein", fault="", location=[])


# ----------------------------------------------------------------------------- the four faults named in the task
def case118_load_x1000():
    net = pn.case118()
    i = 10  # load 10 at bus 13: 14 MW / 1 Mvar -> 14000 MW / 1000 Mvar
    net.load.loc[i, ["p_mw", "q_mvar"]] *= 1000.0
    return net, dict(base="case118", fault="load 10 (bus 13): p_mw and q_mvar multiplied by 1000",
                     location=[("load", i, "p_mw"), ("load", i, "q_mvar")])


def oberrhein_load_x1000():
    net = pn.mv_oberrhein()
    i = int(net.load.index[20])
    net.load.loc[i, ["p_mw", "q_mvar"]] *= 1000.0
    return net, dict(base="mv_oberrhein", fault=f"load {i}: p_mw and q_mvar multiplied by 1000",
                     location=[("load", i, "p_mw"), ("load", i, "q_mvar")])


def case118_trafo_shift():
    net = pn.case118()
    i = 0  # trafo 0: bus 7 (345 kV) - bus 4 (138 kV), inside the meshed grid
    net.trafo.loc[i, "shift_degree"] = 30.0
    return net, dict(base="case118", fault="trafo 0 (bus 7 - bus 4): shift_degree 0 -> 30",
                     location=[("trafo", i, "shift_degree")])


def case118_trafo_shift180():
    net = pn.case118()
    i = 0
    net.trafo.loc[i, "shift_degree"] = 180.0
    return net, dict(base="case118", fault="trafo 0 (bus 7 - bus 4): shift_degree 0 -> 180",
                     location=[("trafo", i, "shift_degree")])


def oberrhein_trafo_shift():
    net = pn.mv_oberrhein()
    i = 114  # radial operation (ring switches open): the wrong shift only rotates one half
    net.trafo.loc[i, "shift_degree"] = 0.0
    return net, dict(base="mv_oberrhein", fault="trafo 114: shift_degree 150 -> 0 (network operated radially)",
                     location=[("trafo", i, "shift_degree")])


def oberrhein_trafo_shift_ring_closed():
    net = pn.mv_oberrhein()
    net.switch["closed"] = True  # close all 6 open ring switches -> both trafos in a loop
    i = 114
    net.trafo.loc[i, "shift_degree"] = 0.0
    return net, dict(base="mv_oberrhein",
                     fault="all ring switches closed and trafo 114: shift_degree 150 -> 0",
                     location=[("trafo", i, "shift_degree")])


def case118_island():
    net = pn.case118()
    idx = _line_between(net, 102, 109) + _line_between(net, 104, 107)
    net.line.loc[idx, "in_service"] = False
    return net, dict(base="case118",
                     fault=f"lines {idx} out of service -> buses 107..111 (3 gens, 4 loads) cut off from the ext_grid",
                     location=[("line", i, "in_service") for i in idx])


def oberrhein_island():
    net = pn.mv_oberrhein()
    # open the switch at a line in the middle of a feeder
    sw = int(net.switch.index[(net.switch.et == "l") & net.switch.closed][40])
    net.switch.loc[sw, "closed"] = False
    return net, dict(base="mv_oberrhein", fault=f"switch {sw} opened -> downstream feeder section cut off",
                     location=[("switch", sw, "closed")])


def case118_line_x0():
    net = pn.case118()
    i = 8  # line 8: bus 3 - bus 10
    net.line.loc[i, "x_ohm_per_km"] = 0.0
    return net, dict(base="case118", fault="line 8 (bus 3 - bus 10): x_ohm_per_km = 0",
                     location=[("line", i, "x_ohm_per_km")])


def oberrhein_line_x0():
    net = pn.mv_oberrhein()
    i = int(net.line.index[30])
    net.line.loc[i, "x_ohm_per_km"] = 0.0
    return net, dict(base="mv_oberrhein", fault=f"line {i}: x_ohm_per_km = 0",
                     location=[("line", i, "x_ohm_per_km")])


def case118_line_rx0():
    net = pn.case118()
    i = 8
    net.line.loc[i, ["r_ohm_per_km", "x_ohm_per_km"]] = 0.0
    return net, dict(base="case118", fault="line 8 (bus 3 - bus 10): r_ohm_per_km = x_ohm_per_km = 0",
                     location=[("line", i, "r_ohm_per_km"), ("line", i, "x_ohm_per_km")])


def oberrhein_line_rx0():
    net = pn.mv_oberrhein()
    i = int(net.line.index[30])
    net.line.loc[i, ["r_ohm_per_km", "x_ohm_per_km"]] = 0.0
    return net, dict(base="mv_oberrhein", fault=f"line {i}: r_ohm_per_km = x_ohm_per_km = 0",
                     location=[("line", i, "r_ohm_per_km"), ("line", i, "x_ohm_per_km")])


# ----------------------------------------------------------------------------- further data errors (baseline table)
def oberrhein_length_m():
    net = pn.mv_oberrhein()
    i = int(net.line.index[30])
    net.line.loc[i, "length_km"] *= 1000.0
    return net, dict(base="mv_oberrhein", fault=f"line {i}: length_km multiplied by 1000 (metres entered as km)",
                     location=[("line", i, "length_km")])


def oberrhein_trafo_sn_kva():
    net = pn.mv_oberrhein()
    i = 114
    net.trafo.loc[i, "sn_mva"] /= 1000.0
    return net, dict(base="mv_oberrhein", fault="trafo 114: sn_mva 25 -> 0.025 (kVA/MVA confusion)",
                     location=[("trafo", i, "sn_mva")])


def oberrhein_bus_vn_wrong():
    net = pn.mv_oberrhein()
    b = int(net.line.from_bus.iloc[30])
    net.bus.loc[b, "vn_kv"] = 0.4
    return net, dict(base="mv_oberrhein", fault=f"bus {b}: vn_kv 20 -> 0.4",
                     location=[("bus", b, "vn_kv")])


def case118_gen_vm_kv():
    net = pn.case118()
    i = 5
    net.gen.loc[i, "vm_pu"] = 138.0 * 0.99
    return net, dict(base="case118", fault="gen 5 (bus 11): vm_pu 0.99 -> 136.62 (kV entered instead of p.u.)",
                     location=[("gen", i, "vm_pu")])


def case118_gen_vm_12():
    net = pn.case118()
    i = 5
    net.gen.loc[i, "vm_pu"] = 1.25
    return net, dict(base="case118", fault="gen 5 (bus 11): vm_pu 0.99 -> 1.25",
                     location=[("gen", i, "vm_pu")])


def oberrhein_trafo_swapped():
    net = pn.mv_oberrhein()
    i = 114
    hv, lv = net.trafo.at[i, "hv_bus"], net.trafo.at[i, "lv_bus"]
    net.trafo.loc[i, "hv_bus"] = lv
    net.trafo.loc[i, "lv_bus"] = hv
    return net, dict(base="mv_oberrhein", fault="trafo 114: hv_bus and lv_bus swapped",
                     location=[("trafo", i, "hv_bus"), ("trafo", i, "lv_bus")])


def oberrhein_c_x1000():
    net = pn.mv_oberrhein()
    net.line["c_nf_per_km"] *= 1000.0
    return net, dict(base="mv_oberrhein", fault="all lines: c_nf_per_km multiplied by 1000 (unit error)",
                     location=[("line", None, "c_nf_per_km")])


def oberrhein_nan_r():
    net = pn.mv_oberrhein()
    i = int(net.line.index[30])
    net.line.loc[i, "r_ohm_per_km"] = np.nan
    return net, dict(base="mv_oberrhein", fault=f"line {i}: r_ohm_per_km = NaN",
                     location=[("line", i, "r_ohm_per_km")])


def oberrhein_all_loads_x1000():
    net = pn.mv_oberrhein()
    net.load[["p_mw", "q_mvar"]] *= 1000.0
    return net, dict(base="mv_oberrhein", fault="all loads: p_mw and q_mvar multiplied by 1000 (kW entered as MW)",
                     location=[("load", None, "p_mw")])


def oberrhein_tap_pos():
    net = pn.mv_oberrhein()
    i = 114
    net.trafo.loc[i, "tap_pos"] = 50
    return net, dict(base="mv_oberrhein", fault="trafo 114: tap_pos -2 -> 50 (tap_max is 9)",
                     location=[("trafo", i, "tap_pos")])


def case118_two_gens_diff_vm():
    net = pn.case118()
    b = int(net.gen.bus.iloc[5])
    pp.create_gen(net, b, p_mw=10.0, vm_pu=1.03)
    return net, dict(base="case118", fault=f"second gen at bus {b} with vm_pu 1.03 (existing gen 5 has 0.99)",
                     location=[("gen", int(net.gen.index[-1]), "vm_pu")])


def oberrhein_no_ext_grid():
    net = pn.mv_oberrhein()
    net.ext_grid["in_service"] = False
    return net, dict(base="mv_oberrhein", fault="both ext_grids out of service",
                     location=[("ext_grid", None, "in_service")])


def oberrhein_neg_r():
    net = pn.mv_oberrhein()
    i = int(net.line.index[30])
    net.line.loc[i, "r_ohm_per_km"] *= -1.0
    return net, dict(base="mv_oberrhein", fault=f"line {i}: r_ohm_per_km sign flipped",
                     location=[("line", i, "r_ohm_per_km")])


def oberrhein_vk_tiny():
    net = pn.mv_oberrhein()
    i = 114
    net.trafo.loc[i, "vk_percent"] = 0.0001
    net.trafo.loc[i, "vkr_percent"] = 0.00001
    return net, dict(base="mv_oberrhein", fault="trafo 114: vk_percent 11.2 -> 0.0001",
                     location=[("trafo", i, "vk_percent")])


def oberrhein_ext_grid_vm_kv():
    net = pn.mv_oberrhein()
    net.ext_grid.loc[0, "vm_pu"] = 110.0
    return net, dict(base="mv_oberrhein", fault="ext_grid 0: vm_pu 1.0 -> 110 (kV entered instead of p.u.)",
                     location=[("ext_grid", 0, "vm_pu")])


def oberrhein_missing_bus():
    net = pn.mv_oberrhein()
    i = int(net.load.index[20])
    net.load.loc[i, "bus"] = 99999
    return net, dict(base="mv_oberrhein", fault=f"load {i}: bus -> 99999 (does not exist)",
                     location=[("load", i, "bus")])


def oberrhein_sgen_x1000():
    net = pn.mv_oberrhein()
    i = int(net.sgen.index[20])
    net.sgen.loc[i, "p_mw"] *= 1000.0
    net.sgen.loc[i, "scaling"] = 1.0  # the default "load" scenario of mv_oberrhein has sgen.scaling = 0
    return net, dict(base="mv_oberrhein", fault=f"sgen {i}: p_mw multiplied by 1000 (and scaling 0 -> 1)",
                     location=[("sgen", i, "p_mw")])


def case118_load_x30():
    net = pn.case118()
    i = 10
    net.load.loc[i, ["p_mw", "q_mvar"]] *= 30.0
    return net, dict(base="case118", fault="load 10 (bus 13): p_mw and q_mvar multiplied by 30",
                     location=[("load", i, "p_mw"), ("load", i, "q_mvar")])


SCENARIOS = {f.__name__: f for f in [
    case118_ok, oberrhein_ok,
    case118_load_x1000, oberrhein_load_x1000,
    case118_trafo_shift, case118_trafo_shift180, oberrhein_trafo_shift, oberrhein_trafo_shift_ring_closed,
    case118_island, oberrhein_island,
    case118_line_x0, oberrhein_line_x0, case118_line_rx0, oberrhein_line_rx0,
    oberrhein_length_m, oberrhein_trafo_sn_kva, oberrhein_bus_vn_wrong, case118_gen_vm_kv, case118_gen_vm_12,
    oberrhein_trafo_swapped, oberrhein_c_x1000, oberrhein_nan_r, oberrhein_all_loads_x1000, oberrhein_tap_pos,
    case118_two_gens_diff_vm, oberrhein_no_ext_grid, oberrhein_neg_r, oberrhein_vk_tiny, oberrhein_ext_grid_vm_kv,
    oberrhein_missing_bus, oberrhein_sgen_x1000, case118_load_x30,
]}
