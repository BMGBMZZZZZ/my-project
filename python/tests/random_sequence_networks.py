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

import copy

import numpy as np
import pandapower as pp
from pi_section import pi_section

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


def with_impedance_elements(net, seed, up_to_degree=0.0):
    """``net`` with a second transformer beside some of the others, and the same with some of them written as impedance
    elements, in either direction. With ``up_to_degree`` some of these turn the voltage by an angle of their own, up to
    that size, beside that of the transformer. Without what a fault leaves out: magnetising and vector groups."""
    rng = np.random.default_rng(1_000_000 + seed)
    net = copy.deepcopy(net)
    net.trafo[["pfe_kw", "i0_percent"]], net.trafo["vector_group"] = 0.0, None
    beside = net.trafo[rng.random(len(net.trafo)) < 0.5]
    beside.index = range(len(net.trafo), len(net.trafo) + len(beside))
    beside = beside.assign(vk_percent=beside.vk_percent * 1.3, sn_mva=beside.sn_mva * 0.8)
    for t, row in beside.iterrows():
        net.trafo.loc[t] = row
    other = copy.deepcopy(net)
    for t in net.trafo.index[rng.random(len(net.trafo)) < 0.5]:
        row = net.trafo.loc[t]
        (high, low), r = (row.hv_bus, row.lv_bus), row.vkr_percent / 100.0
        z = complex(r, np.sqrt((row.vk_percent / 100.0) ** 2 - r**2))
        ratio = row.vn_hv_kv / net.bus.vn_kv[high]
        shift = row.shift_degree + up_to_degree * float(rng.uniform(-1.0, 1.0)) * (rng.random() < 0.6)
        if rng.random() < 0.5:
            high, low, z, ratio, shift = low, high, z * ratio**2, 1.0 / ratio, -shift
        pi_section(other, high, low, z.real, z.imag, 0.0, ratio, shift, row.sn_mva)
        other.trafo.drop(index=t, inplace=True)
    return net, other


# the groups of three windings that pandapower has a zero-sequence model for
GROUPS_OF_THREE = (
    "YNyd", "YNdy", "Yynd", "Ydyn", "YNynd", "YNdyn", "YNdd", "YNyy", "Dynyn", "Yyy", "Ddd", "Dyd", "Yyd",
)  # fmt: skip


def random_net_with_three_windings(seed, groups=GROUPS_OF_THREE):
    """A network as :func:`random_net` draws it, with one or two
    three-winding transformers at 110 kV beside it, each with a line at 35 kV
    and a reactor at 10 kV, for line-to-earth faults.

    Everything has a capacitance to earth. Where a part has none pandapower
    joins it to the rest with an impedance of 1e20 per unit, and what is left
    of the zero sequence then is rounding, at times in the whole network.
    """
    rng = np.random.default_rng(seed)
    net, options = random_net(int(rng.integers(1 << 30)))
    options["fault"] = "1ph"
    options.pop("bus", None)
    hv = net.bus.index[net.bus.vn_kv == 110.0]
    for _ in range(int(rng.integers(1, 3))):
        group = str(rng.choice(groups))
        star = [letter == "y" for letter in group.lower().replace("n", "")]
        shift = [0.0 if s == star[0] else float(rng.choice([30.0, 330.0])) for s in star]
        mv, lv = pp.create_bus(net, 35.0), pp.create_bus(net, 10.0)
        vk = rng.uniform(6, 18, 3)
        vk0 = vk * rng.uniform(0.8, 1, 3)
        at = pp.create_transformer3w_from_parameters(
            net, hv_bus=int(rng.choice(hv)), mv_bus=mv, lv_bus=lv,
            vn_hv_kv=float(rng.choice([110.0, 115.0, 121.0])), vn_mv_kv=float(rng.choice([35.0, 38.5])),
            vn_lv_kv=float(rng.choice([10.0, 10.5, 11.0])),
            sn_hv_mva=float(rng.uniform(20, 90)), sn_mv_mva=float(rng.uniform(20, 90)),
            sn_lv_mva=float(rng.uniform(10, 60)), vk_hv_percent=vk[0], vk_mv_percent=vk[1], vk_lv_percent=vk[2],
            vkr_hv_percent=0.3, vkr_mv_percent=0.4, vkr_lv_percent=0.35, pfe_kw=0.0, i0_percent=0.0,
            vk0_hv_percent=vk0[0], vk0_mv_percent=vk0[1], vk0_lv_percent=vk0[2],
            vkr0_hv_percent=0.3, vkr0_mv_percent=0.3, vkr0_lv_percent=0.4,
            vector_group=group, shift_mv_degree=shift[1], shift_lv_degree=shift[2],
        )  # fmt: skip
        end = pp.create_bus(net, 35.0)
        pp.create_line_from_parameters(
            net, mv, end, float(rng.uniform(1, 9)), r_ohm_per_km=0.12, x_ohm_per_km=0.4, c_nf_per_km=0.0, max_i_ka=1.0,
            r0_ohm_per_km=0.3, x0_ohm_per_km=1.2, c0_nf_per_km=float(rng.uniform(5, 200)), g0_us_per_km=0.0,
            endtemp_degree=80.0,
        )  # fmt: skip
        behind = pp.create_bus(net, 10.0)
        pp.create_impedance(
            net, lv, behind, sn_mva=20.0, rft_pu=0.001, xft_pu=float(rng.uniform(0.02, 0.1)), rtf_pu=0.0015,
            xtf_pu=0.05, rft0_pu=0.002, xft0_pu=float(rng.uniform(0.02, 0.1)), rtf0_pu=0.003,
            xtf0_pu=float(rng.uniform(0.02, 0.1)), gf_pu=0.0, bf_pu=0.0, gt_pu=0.0, bt_pu=0.0,
            gf0_pu=float(rng.uniform(0, 1e-4)), bf0_pu=float(rng.uniform(1e-3, 1e-2)),
            gt0_pu=float(rng.uniform(0, 1e-4)), bt0_pu=float(rng.uniform(1e-3, 1e-2)),
        )  # fmt: skip
        r = rng.random()
        if r < 0.3:  # a side that takes no part; a delta there is closed in itself all the same
            net.bus.loc[behind, "in_service"] = False
            if r < 0.15:
                net.bus.loc[lv, "in_service"] = False
            else:
                pp.create_switch(net, lv, at, "t3", closed=False)
    return net, options
