"""Random networks with short-circuit data, for comparisons with pandapower.

Every network has a feeder, 110 kV lines, a 110/20 kV transformer, a 20 kV
network that is a tree with some loops, and at random: 0.4 kV transformers,
a three-winding transformer, generators, motors, converters, an asynchronous
generator, switches of all kinds, lines out of service, loads. The options
of the calculation are drawn with it.

Left out on purpose, because perunit differs from pandapower there (see
docs/reports/M2S.md): two machines with an impedance at one bus, ward
equivalents, impedance elements that differ by direction.
"""

import numpy as np
import pandapower as pp


def random_net(seed):
    """A network and the options of a short-circuit calculation, from a seed."""
    rng = np.random.default_rng(seed)
    net = pp.create_empty_network(sn_mva=float(rng.choice([1.0, 10.0, 100.0])))
    hv = [pp.create_bus(net, 110.0) for _ in range(rng.integers(1, 4))]
    mv = [pp.create_bus(net, 20.0) for _ in range(rng.integers(3, 9))]
    lv = [pp.create_bus(net, 0.4) for _ in range(rng.integers(0, 4))]
    free = set(hv + mv + lv)                       # buses without a source yet
    def source_bus(pool):
        pool = [b for b in pool if b in free]
        if not pool: return None
        b = int(rng.choice(pool)); free.discard(b); return b
    pp.create_ext_grid(net, source_bus(hv), s_sc_max_mva=float(rng.uniform(1000, 8000)), rx_max=float(rng.uniform(0.05, 0.3)),
                       s_sc_min_mva=float(rng.uniform(500, 1000)), rx_min=float(rng.uniform(0.1, 0.5)))
    for a, b in zip(hv, hv[1:]):
        pp.create_line(net, a, b, float(rng.uniform(1, 30)), "149-AL1/24-ST1A 110.0", parallel=int(rng.integers(1, 3)))
    pp.create_transformer(net, hv[-1], mv[0], str(rng.choice(["25 MVA 110/20 kV", "40 MVA 110/20 kV", "63 MVA 110/20 kV"])))
    for i in range(1, len(mv)):                    # a tree, then some loops
        pp.create_line(net, mv[int(rng.integers(0, i))], mv[i], float(rng.uniform(0.3, 6)), "NA2XS2Y 1x240 RM/25 12/20 kV")
    for _ in range(rng.integers(0, 3)):
        a, b = rng.choice(mv, 2, replace=False)
        pp.create_line(net, int(a), int(b), float(rng.uniform(0.3, 6)), "NA2XS2Y 1x240 RM/25 12/20 kV")
    for b in lv:
        pp.create_transformer(net, int(rng.choice(mv)), b, str(rng.choice(["0.4 MVA 20/0.4 kV", "0.63 MVA 20/0.4 kV"])))
    if rng.random() < 0.3 and len(hv) > 0:
        t = pp.create_bus(net, 10.0); free.add(t)
        pp.create_transformer3w(net, hv[0], int(rng.choice(mv)), t, "63/25/38 MVA 110/20/10 kV")
    net.line["endtemp_degree"] = rng.uniform(60, 250, len(net.line))
    for _ in range(rng.integers(0, 3)):
        b = source_bus(mv)
        if b is not None:
            pp.create_gen(net, b, 1.0, 1.0, vn_kv=float(rng.uniform(19, 22)), sn_mva=float(rng.uniform(2, 30)), xdss_pu=float(rng.uniform(0.1, 0.3)),
                          rdss_ohm=float(rng.uniform(0.01, 0.2)), cos_phi=float(rng.uniform(0.8, 1.0)), pg_percent=float(rng.choice([0.0, 5.0])))
    for _ in range(rng.integers(0, 3)):
        b = source_bus(mv + lv)
        if b is not None:
            vn = net.bus.vn_kv[b]
            pp.create_motor(net, b, pn_mech_mw=float(rng.uniform(0.02, 1.0)) * (0.1 if vn < 1 else 1), cos_phi=0.9, cos_phi_n=float(rng.uniform(0.8, 0.9)),
                            efficiency_n_percent=float(rng.uniform(90, 97)), lrc_pu=float(rng.uniform(4, 7)), rx=float(rng.uniform(0.1, 0.45)), vn_kv=float(vn))
    for _ in range(rng.integers(0, 4)):            # converters may share buses with anything
        b = int(rng.choice(mv + lv))
        pp.create_sgen(net, b, 0.5, sn_mva=float(rng.uniform(0.1, 5)), k=float(rng.uniform(1.0, 1.5)))
    if rng.random() < 0.3:
        b = source_bus(mv)
        if b is not None:
            pp.create_sgen(net, b, 0.5, sn_mva=float(rng.uniform(1, 5)), generator_type="async", lrc_pu=float(rng.uniform(4, 7)), rx=float(rng.uniform(0.1, 0.4)), current_source=False)
    if len(net.sgen) and "current_angle_degree" not in net.sgen and rng.random() < 0.3:
        net.sgen["current_angle_degree"] = rng.uniform(-90, -30, len(net.sgen))
    for _ in range(rng.integers(0, 3)):            # switches
        kind = rng.choice(["l", "b", "bz", "oos"])
        if kind == "l":
            i = int(rng.integers(0, len(net.line))); pp.create_switch(net, int(net.line.from_bus[i]), i, "l", closed=bool(rng.random() < 0.4))
        elif kind == "oos":
            net.line.loc[int(rng.integers(0, len(net.line))), "in_service"] = False
        else:
            n = pp.create_bus(net, 20.0)
            pp.create_switch(net, int(rng.choice(mv)), n, "b", closed=bool(rng.random() < 0.8), z_ohm=float(rng.uniform(0.01, 0.5)) if kind == "bz" else 0.0)
    for b in rng.choice(net.bus.index, 2): pp.create_load(net, int(b), 0.5, 0.1)
    options = dict(case=str(rng.choice(["max", "min"])), ip=bool(rng.random() < 0.7), ith=bool(rng.random() < 0.7), tk_s=float(rng.choice([0.1, 1.0, 3.0])),
                   lv_tol_percent=int(rng.choice([6, 10])))
    r = rng.random()
    if r < 0.2: options["topology"] = "radial"
    elif r < 0.35: options.update(topology="meshed", kappa_method="B")
    if rng.random() < 0.3: options.update(r_fault_ohm=float(rng.uniform(0, 0.5)), x_fault_ohm=float(rng.uniform(0, 0.5)))
    if rng.random() < 0.2: options["bus"] = [int(b) for b in rng.choice(net.bus.index, 3, replace=False)]
    return net, options


GROUPS = ["Dyn", "YNd", "YNy", "Yyn", "YNyn", "ZNd", "Yd", "Dy", "Yy", "Dd"]


def with_zero_sequence(net, seed, *, earth=True):
    """Adds zero-sequence data at random to a network of ``random_net``.

    External grids get ``x0x`` and ``r0x0``, lines ``r0``, ``x0``, ``c0``
    (a third of them none), transformers a vector group, the
    zero-sequence data it needs, a neutral impedance or none, and at times
    rated voltages off the nominal ones. With ``earth``, for a fault to
    earth, three-winding transformers are removed: their zero-sequence
    model is not established (pandapower wants zero-sequence data even for
    one out of service).
    """
    rng = np.random.default_rng(seed + 2 * 10**6)
    for case in ("max", "min"):
        net.ext_grid[f"x0x_{case}"] = rng.uniform(0.5, 3.0, len(net.ext_grid))
        net.ext_grid[f"r0x0_{case}"] = rng.uniform(0.05, 0.5, len(net.ext_grid))
    n = len(net.line)
    net.line["r0_ohm_per_km"] = net.line.r_ohm_per_km * rng.uniform(2.0, 4.0, n)
    net.line["x0_ohm_per_km"] = net.line.x_ohm_per_km * rng.uniform(2.5, 4.0, n)
    net.line["c0_nf_per_km"] = net.line.c_nf_per_km * rng.uniform(0.5, 1.0, n) * (rng.random(n) < 0.67)
    n = len(net.trafo)
    net.trafo["vector_group"] = rng.choice(GROUPS, n)
    net.trafo["vk0_percent"] = net.trafo.vk_percent * rng.uniform(0.8, 1.0, n)
    net.trafo["vkr0_percent"] = net.trafo.vkr_percent * rng.uniform(0.8, 1.2, n)
    net.trafo["mag0_percent"] = rng.uniform(20.0, 200.0, n)
    net.trafo["mag0_rx"] = rng.uniform(0.0, 0.5, n)
    net.trafo["si0_hv_partial"] = rng.uniform(0.3, 0.9, n)
    neutral = rng.random(n) < 0.5
    net.trafo["xn_ohm"] = np.where(neutral, rng.uniform(0.0, 30.0, n), np.nan)
    net.trafo["rn_ohm"] = np.where(neutral, rng.uniform(0.0, 30.0, n), np.nan)
    off = rng.random(n) < 0.3
    net.trafo.loc[off, "vn_hv_kv"] *= rng.uniform(0.95, 1.05, int(off.sum()))
    net.trafo.loc[off, "vn_lv_kv"] *= rng.uniform(0.95, 1.05, int(off.sum()))
    net.trafo["parallel"] = rng.choice([1, 1, 2], n)
    if earth and len(net.trafo3w):
        net.trafo3w.drop(net.trafo3w.index, inplace=True)
    return net
