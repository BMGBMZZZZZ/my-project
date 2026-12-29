"""Random networks with zero-sequence data, for comparisons of unbalanced
faults with pandapower.

Every network has a feeder, 110 kV lines, a 110/20 kV transformer, a 20 kV
network that is a tree with some loops, and at random: 0.4 kV transformers,
a second feeding transformer, motors, an asynchronous generator, switches
of all kinds, lines out of service, loads. Vector groups, neutral
impedances, the zero-sequence data of every element and the options of the
calculation are drawn with it.

``what`` switches on what perunit does differently from pandapower on
purpose (see docs/ROADMAP.md and docs/reports/S.md); without it the
networks are those both read alike.
"""

import numpy as np
import pandapower as pp

GROUPS = ["Dyn", "YNd", "Yyn", "YNy", "YNyn", "ZNd", "ZNyn", "Yy", "Dd", "Yd", "Dy"]
ODD = {"Dyn", "YNd", "Yd", "Dy", "ZNyn"}


def random_net(seed, what=()):
    """A network and the options of a short-circuit calculation, from a seed."""
    rng = np.random.default_rng(seed)
    net = pp.create_empty_network(sn_mva=float(rng.choice([1.0, 10.0, 100.0])))
    hv = [pp.create_bus(net, 110.0) for _ in range(rng.integers(1, 4))]
    mv = [pp.create_bus(net, 20.0) for _ in range(rng.integers(3, 9))]
    lv = [pp.create_bus(net, 0.4) for _ in range(rng.integers(0, 4))]
    isolated_feeder = "isolated feeder" in what
    pp.create_ext_grid(
        net, hv[0], s_sc_max_mva=float(rng.uniform(1000, 8000)), rx_max=float(rng.uniform(0.05, 0.3)),
        s_sc_min_mva=float(rng.uniform(500, 1000)), rx_min=float(rng.uniform(0.1, 0.5)),
        x0x_max=np.inf if isolated_feeder else float(rng.uniform(0.5, 4)), r0x0_max=float(rng.uniform(0.05, 0.5)),
        x0x_min=np.inf if isolated_feeder else float(rng.uniform(0.5, 4)), r0x0_min=float(rng.uniform(0.05, 0.5)),
    )  # fmt: skip
    for a, b in zip(hv, hv[1:]):
        pp.create_line(net, a, b, float(rng.uniform(1, 30)), "149-AL1/24-ST1A 110.0", parallel=int(rng.integers(1, 3)))
    feeding = ["25 MVA 110/20 kV", "40 MVA 110/20 kV", "63 MVA 110/20 kV"]
    pp.create_transformer(net, hv[-1], mv[0], str(rng.choice(feeding)))
    if rng.random() < 0.3:
        pp.create_transformer(net, hv[0], int(rng.choice(mv)), str(rng.choice(feeding)))
    for i in range(1, len(mv)):  # a tree, then some loops
        pp.create_line(net, mv[int(rng.integers(0, i))], mv[i], float(rng.uniform(0.3, 6)), "NA2XS2Y 1x240 RM/25 12/20 kV")
    for _ in range(rng.integers(0, 3)):
        a, b = rng.choice(mv, 2, replace=False)
        pp.create_line(net, int(a), int(b), float(rng.uniform(0.3, 6)), "NA2XS2Y 1x240 RM/25 12/20 kV")
    for b in lv:
        pp.create_transformer(net, int(rng.choice(mv)), b, str(rng.choice(["0.4 MVA 20/0.4 kV", "0.63 MVA 20/0.4 kV"])))

    n = len(net.line)
    net.line["endtemp_degree"] = rng.uniform(60, 250, n)
    net.line["r0_ohm_per_km"] = net.line.r_ohm_per_km * rng.uniform(1, 5, n)
    net.line["x0_ohm_per_km"] = net.line.x_ohm_per_km * rng.uniform(1, 4, n)
    net.line["c0_nf_per_km"] = net.line.c_nf_per_km * rng.uniform(0.3, 1, n)

    n = len(net.trafo)
    # A star against a delta turns by an odd multiple of 30 degrees, two
    # alike by an even one; the feeding transformers turn alike, or the
    # loop they close has no angle.
    odd = np.array([g in ODD for g in GROUPS])
    feeding_odd = bool(rng.random() < 0.6)
    groups = np.array(GROUPS)
    feeds = (net.trafo.vn_hv_kv > 100).to_numpy()
    drawn = [str(rng.choice(groups[odd == feeding_odd] if feeds[i] else groups)) for i in range(n)]
    net.trafo["vector_group"] = drawn
    net.trafo["shift_degree"] = [
        (150.0 if feeding_odd else 0.0) if feeds[i]
        else float(rng.choice([30.0, 150.0, 330.0] if drawn[i] in ODD else [0.0, 180.0]))
        for i in range(n)
    ]  # fmt: skip
    net.trafo["vk0_percent"] = net.trafo.vk_percent * rng.uniform(0.7, 1.2, n)
    net.trafo["vkr0_percent"] = net.trafo.vkr_percent * rng.uniform(0.7, 1.5, n)
    net.trafo["mag0_percent"] = rng.uniform(5, 100, n)
    net.trafo["mag0_rx"] = rng.uniform(0, 0.3, n)
    net.trafo["si0_hv_partial"] = rng.uniform(0.1, 0.9, n)
    with_neutral = rng.random(n) < 0.4
    if "neutral of YNyn" not in what:
        with_neutral &= (net.trafo.vector_group != "YNyn").to_numpy()
    net.trafo["rn_ohm"] = np.where(with_neutral, rng.uniform(0, 20, n), 0.0)
    net.trafo["xn_ohm"] = np.where(with_neutral, rng.uniform(0, 20, n), 0.0)
    if "zigzag off its ratio" in what:
        net.trafo.loc[net.trafo.vector_group.str.startswith("ZN"), "vn_hv_kv"] *= 1.05

    for _ in range(rng.integers(0, 3)):
        b = int(rng.choice(mv + lv))
        vn = net.bus.vn_kv[b]
        if b not in set(net.motor.bus):
            pp.create_motor(
                net, b, pn_mech_mw=float(rng.uniform(0.02, 1.0)) * (0.1 if vn < 1 else 1), cos_phi=0.9,
                cos_phi_n=float(rng.uniform(0.8, 0.9)), efficiency_n_percent=float(rng.uniform(90, 97)),
                lrc_pu=float(rng.uniform(4, 7)), rx=float(rng.uniform(0.1, 0.45)), vn_kv=float(vn),
            )  # fmt: skip
    if rng.random() < 0.3:
        free = [b for b in mv if b not in set(net.motor.bus)]
        if free:
            pp.create_sgen(
                net, int(rng.choice(free)), 0.5, sn_mva=float(rng.uniform(1, 5)), generator_type="async",
                lrc_pu=float(rng.uniform(4, 7)), rx=float(rng.uniform(0.1, 0.4)), current_source=False,
            )  # fmt: skip
    for _ in range(rng.integers(0, 3)):  # switches
        kind = rng.choice(["l", "b", "bz", "oos"])
        if kind == "l":
            i = int(rng.integers(0, len(net.line)))
            pp.create_switch(net, int(net.line.from_bus[i]), i, "l", closed=bool(rng.random() < 0.4))
        elif kind == "oos":
            net.line.loc[int(rng.integers(0, len(net.line))), "in_service"] = False
        else:
            extra = pp.create_bus(net, 20.0)
            z = float(rng.uniform(0.01, 0.5)) if kind == "bz" else 0.0
            pp.create_switch(net, int(rng.choice(mv)), extra, "b", closed=bool(rng.random() < 0.8), z_ohm=z)
    for b in rng.choice(net.bus.index, 2):
        pp.create_load(net, int(b), 0.5, 0.1)
    options = dict(
        fault=str(rng.choice(["1ph", "2ph"])), case=str(rng.choice(["max", "min"])), ip=bool(rng.random() < 0.7),
        ith=bool(rng.random() < 0.7), tk_s=float(rng.choice([0.1, 1.0, 3.0])), lv_tol_percent=int(rng.choice([6, 10])),
    )  # fmt: skip
    r = rng.random()
    if r < 0.2:
        options["topology"] = "radial"
    elif r < 0.35:
        options.update(topology="meshed", kappa_method="B", ith=False)  # method B is for the peak only
    if rng.random() < 0.3:
        options.update(r_fault_ohm=float(rng.uniform(0, 0.5)), x_fault_ohm=float(rng.uniform(0, 0.5)))
        if "topology" not in options and (options["ip"] or options["ith"]):
            options["x_fault_ohm"] = 0.0  # method C of pandapower does not scale it
    if rng.random() < 0.2:
        options["bus"] = [int(b) for b in rng.choice(net.bus.index, 3, replace=False)]
    return net, options
