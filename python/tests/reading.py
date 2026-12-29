"""The network to hand to pandapower so that it calculates what perunit does.

perunit's short-circuit currents differ from pandapower's in places, on
purpose (``docs/reports/M2S.md``). Where such a difference amounts to
another reading of the same data, the comparison need not leave the place
out: pandapower gets the data that make its reading perunit's, and has to
arrive at the same currents.
"""

import copy

import numpy as np

ASYNCHRONOUS = ("async", "async_doubly_fed")


def for_pandapower(net, options):
    """A copy of ``net`` for ``pandapower.shortcircuit.calc_sc`` with ``options``."""
    net = copy.deepcopy(net)
    for table in ("trafo", "trafo3w"):
        # the impedance is that of the principal tap, not that of a table for tap_pos
        if "tap_dependency_table" in net[table]:
            net[table]["tap_dependency_table"] = False
    if options.get("case", "max") == "min":
        _without_generator_correction(net, options)
        _without_asynchronous_generators(net)
    return net


def _without_generator_correction(net, options):
    """K_G is 1 for the lowest currents. pandapower applies it there with c_max.

    ``K_G = Un / (U_rG (1 + p_G)) c_max / (1 + x"d sin(phi))``: with cos(phi) = 1,
    no range of regulation and ``U_rG = c_max Un`` it is 1; ``x"d`` is
    referred to that voltage, so the reactance in ohm stays what it was.
    """
    if not len(net.gen):
        return
    gen, vn_bus = net.gen, net.bus.vn_kv.loc[net.gen.bus].to_numpy()
    c_max = np.where((vn_bus < 1.0) & (options.get("lv_tol_percent", 10) == 6), 1.05, 1.1)
    gen["xdss_pu"] *= (gen.vn_kv / (c_max * vn_bus)) ** 2
    gen["vn_kv"] = c_max * vn_bus
    gen["cos_phi"] = 1.0
    if "pg_percent" in gen:
        gen["pg_percent"] = 0.0


def _without_asynchronous_generators(net):
    """Asynchronous and doubly-fed generators feed the highest currents only, as motors do."""
    if "generator_type" in net.sgen:
        net.sgen.loc[net.sgen.generator_type.isin(ASYNCHRONOUS), "in_service"] = False
