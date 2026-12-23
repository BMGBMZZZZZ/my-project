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
networks are those both read alike. The thermal current is the exception:
the options drawn ask for it under method B for meshed networks too,
where perunit's is its own (docs/reports/M2S.md, differences 14 and 15),
and the comparisons put pandapower's right first (thermal_current.py).

``what`` also adds elements, from a random stream of their own, so that
the rest of the network of a seed and its options stay what they are
without them:

* ``"three windings"``: one or two three-winding transformers from 110 kV
  to the 20 kV network and to a 10 kV network of their own (a line, and at
  random a feeder with zero-sequence data), with a vector group pandapower
  has for three windings, three ratings and rated voltages off the nominal
  voltages of the buses;
* ``"impedances"``: one to three impedance elements between 20 kV buses,
  whose zero-sequence values differ in the two directions and have
  admittances to earth. Their positive-sequence values are the same in
  both directions: where they differ pandapower's peak current is another
  (docs/reports/M2S.md, difference 5);
* ``"power station units"``: one or two generators at 110 kV buses, each at
  a bus of its own behind a unit transformer (YNd or Yd, at random with an
  impedance at its neutral), and at random an auxiliary transformer with a
  motor at the generator's bus. At the bus of such a generator perunit
  differs from pandapower for a line-to-earth fault on purpose
  (docs/reports/G.md): ``unit_generator_buses`` says which buses these are.
"""

import numpy as np
import pandapower as pp
from random_sc_networks import add_power_station_units

GROUPS = ["Dyn", "YNd", "Yyn", "YNy", "YNyn", "ZNd", "ZNyn", "Yy", "Dd", "Yd", "Dy"]
ODD = {"Dyn", "YNd", "Yd", "Dy", "ZNyn"}

# The vector groups pandapower 3.5.6 has for three windings: the nine it
# models and some of the eight that pass no zero-sequence current, by
# whether the medium-voltage winding turns against the high-voltage one by
# an odd multiple of 30 degrees.
GROUPS_3W = {
    False: ["YNyd", "Yynd", "YNynd", "YNyy", "Yyd", "Yyy", "Ddy"],
    True: ["YNdy", "Ydyn", "YNdyn", "YNdd", "Dynyn", "Dyd", "Ydd"],
}


def windings_3w(group):
    """The letters of the three windings of a vector group, in lower case."""
    rest, found = group.lower(), []
    while rest:
        letters = next(name for name in ("yn", "y", "d") if rest.startswith(name))
        found.append(letters)
        rest = rest[len(letters) :]
    return found


def add_three_winding_transformers(net, rng, hv, mv, shift_mv):
    """One or two three-winding transformers from a 110 kV bus to a 20 kV
    bus and to a 10 kV network of their own. They run in parallel with the
    feeding transformers, so their medium-voltage winding turns as those
    do, by ``shift_mv`` degrees."""
    for _ in range(rng.integers(1, 3)):
        group = str(rng.choice(GROUPS_3W[shift_mv != 0.0]))
        high, _, low = windings_3w(group)
        if (high == "d") != (low == "d"):
            # two earthed stars at 20 and 10 kV pass zero-sequence current: the same angle or 180 degrees more
            shift_lv = float(rng.choice([150.0, 330.0] if group == "Dynyn" else [30.0, 150.0, 330.0]))
        else:
            shift_lv = float(rng.choice([0.0, 180.0]))
        ends = [pp.create_bus(net, 10.0) for _ in range(2)]
        sn = float(rng.uniform(25, 63))
        vk = rng.uniform([8, 5, 12], [14, 9, 20])
        vkr = rng.uniform(0.2, 0.8, 3)
        pp.create_transformer3w_from_parameters(
            net, int(rng.choice(hv)), int(rng.choice(mv)), ends[0], vn_hv_kv=float(110 * rng.uniform(0.97, 1.07)),
            vn_mv_kv=float(20 * rng.uniform(0.97, 1.07)), vn_lv_kv=float(10 * rng.uniform(0.97, 1.07)),
            sn_hv_mva=sn, sn_mv_mva=float(sn * rng.uniform(0.5, 1)), sn_lv_mva=float(sn * rng.uniform(0.2, 0.6)),
            vk_hv_percent=float(vk[0]), vk_mv_percent=float(vk[1]), vk_lv_percent=float(vk[2]),
            vkr_hv_percent=float(vkr[0]), vkr_mv_percent=float(vkr[1]), vkr_lv_percent=float(vkr[2]),
            pfe_kw=0.0, i0_percent=0.0, shift_mv_degree=shift_mv, shift_lv_degree=shift_lv, vector_group=group,
            vk0_hv_percent=float(vk[0] * rng.uniform(0.7, 1.1)), vk0_mv_percent=float(vk[1] * rng.uniform(0.7, 1.1)),
            vk0_lv_percent=float(vk[2] * rng.uniform(0.7, 1.1)), vkr0_hv_percent=float(vkr[0] * rng.uniform(0.7, 1.5)),
            vkr0_mv_percent=float(vkr[1] * rng.uniform(0.7, 1.5)), vkr0_lv_percent=float(vkr[2] * rng.uniform(0.7, 1.5)),
        )  # fmt: skip
        pp.create_line_from_parameters(
            net, ends[0], ends[1], float(rng.uniform(0.3, 4)), r_ohm_per_km=0.2, x_ohm_per_km=0.3, c_nf_per_km=300.0,
            max_i_ka=0.5, r0_ohm_per_km=float(rng.uniform(0.3, 1)), x0_ohm_per_km=float(rng.uniform(0.4, 1.2)),
            c0_nf_per_km=float(rng.uniform(100, 300)), endtemp_degree=float(rng.uniform(60, 250)),
        )  # fmt: skip
        if rng.random() < 0.5:
            pp.create_ext_grid(
                net, ends[1], s_sc_max_mva=float(rng.uniform(100, 400)), rx_max=float(rng.uniform(0.1, 0.4)),
                s_sc_min_mva=float(rng.uniform(50, 100)), rx_min=float(rng.uniform(0.1, 0.5)),
                x0x_max=float(rng.uniform(0.5, 3)), r0x0_max=float(rng.uniform(0.05, 0.5)),
                x0x_min=float(rng.uniform(0.5, 3)), r0x0_min=float(rng.uniform(0.05, 0.5)),
            )  # fmt: skip


def add_impedances(net, rng, mv):
    """One to three impedance elements between 20 kV buses."""
    for _ in range(rng.integers(1, 4)):
        a, b = rng.choice(mv, 2, replace=False)
        r, x = float(rng.uniform(0.005, 0.05)), float(rng.uniform(0.02, 0.2))
        pp.create_impedance(
            net, int(a), int(b), rft_pu=r, xft_pu=x, sn_mva=float(rng.uniform(10, 40)),
            rft0_pu=float(r * rng.uniform(1, 4)), xft0_pu=float(x * rng.uniform(1, 4)),
            rtf0_pu=float(r * rng.uniform(1, 4)), xtf0_pu=float(x * rng.uniform(1, 4)),
            gf0_pu=float(rng.uniform(0, 0.002)), bf0_pu=float(rng.uniform(0, 0.01)),
            gt0_pu=float(rng.uniform(0, 0.002)), bt0_pu=float(rng.uniform(0, 0.01)),
        )  # fmt: skip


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
        options.update(topology="meshed", kappa_method="B")
    if rng.random() < 0.3:
        options.update(r_fault_ohm=float(rng.uniform(0, 0.5)), x_fault_ohm=float(rng.uniform(0, 0.5)))
    if rng.random() < 0.2:
        options["bus"] = [int(b) for b in rng.choice(net.bus.index, 3, replace=False)]
    # What `what` adds comes last and from a stream of its own: everything
    # above is the same with it and without it.
    added = np.random.default_rng([seed, 2])
    if "three windings" in what:
        add_three_winding_transformers(net, added, hv, mv, 150.0 if feeding_odd else 0.0)
    if "impedances" in what:
        add_impedances(net, added, mv)
    if "power station units" in what:
        add_power_station_units(net, np.random.default_rng([seed, 3]), hv, zero_sequence=True)
    return net, options


def unit_generator_buses(net):
    """The buses at which the generator of a power station unit is."""
    if "power_station_trafo" not in net.gen:
        return []
    return [int(bus) for bus in net.gen.bus[net.gen.power_station_trafo.notna() & net.gen.in_service]]
