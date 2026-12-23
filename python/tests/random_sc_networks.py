"""Random networks with short-circuit data, for comparisons with pandapower.

Every network has a feeder, 110 kV lines, a 110/20 kV transformer, a 20 kV
network that is a tree with some loops, and at random: 0.4 kV transformers,
a three-winding transformer, generators, motors, converters, an asynchronous
generator, switches of all kinds, lines out of service, loads. The options
of the calculation are drawn with it.

Left out on purpose, because perunit differs from pandapower there (see
docs/reports/M2S.md): two machines with an impedance at one bus, ward
equivalents, impedance elements that differ by direction.

Not left out, though perunit differs there too: the thermal current under
method B for meshed networks and above a factor of the peak current of
1.99 (differences 15 and 14 there). The options drawn ask for it, and the
comparisons put pandapower's thermal currents right first
(thermal_current.py).

``what`` adds elements, from a random stream of their own, so that the rest
of the network of a seed and its options stay what they are without them:

* ``"power station units"``: one or two generators at 110 kV buses, each at
  a bus of its own behind a unit transformer with or without an on-load tap
  changer, and at random an auxiliary transformer with a motor at the
  generator's bus. What perunit does differently from pandapower for such
  units (docs/reports/G.md) is not drawn: an off-load tap that is given by
  the tap range alone, two units at one bus.
"""

import numpy as np
import pandapower as pp


def add_power_station_units(net, rng, hv, zero_sequence=False):
    """One or two power station units at 110 kV buses, with zero-sequence
    data if asked for. Returns the buses of their generators."""
    at = []
    for _ in range(rng.integers(1, 3)):
        vn = float(rng.choice([10.0, 20.0]))
        rated = vn * float(rng.choice([1.0, 1.05]))  # of the generator; its bus has the nominal voltage
        sn = float(rng.uniform(30, 150))
        oltc = bool(rng.random() < 0.5)
        bus = pp.create_bus(net, vn)
        zero = {}
        if zero_sequence:
            group = str(rng.choice(["YNd", "Yd"]))
            earthed = group == "YNd" and rng.random() < 0.5
            vk0, vkr0 = float(rng.uniform(9, 14)), float(rng.uniform(0.2, 0.5))
            zero = dict(
                vector_group=group, shift_degree=float(rng.choice([30.0, 150.0, 330.0])), vk0_percent=vk0, vkr0_percent=vkr0,
                mag0_percent=float(rng.uniform(5, 100)), mag0_rx=float(rng.uniform(0, 0.3)), si0_hv_partial=float(rng.uniform(0.1, 0.9)),
                xn_ohm=float(rng.uniform(0, 30)) if earthed else 0.0, rn_ohm=float(rng.uniform(0, 5)) if earthed else 0.0,
            )  # fmt: skip
        trafo = pp.create_transformer_from_parameters(
            net, int(rng.choice(hv)), bus, sn_mva=sn, vn_hv_kv=float(110 * rng.uniform(1.0, 1.1)), vn_lv_kv=rated * float(rng.choice([1.0, 0.97])),
            vk_percent=float(rng.uniform(10, 16)), vkr_percent=float(rng.uniform(0.2, 0.6)), pfe_kw=0.0, i0_percent=0.0, power_station_unit=True,
            oltc=oltc, pt_percent=float(rng.choice([np.nan, -3.0, 0.0, 4.0])), **zero,
        )  # fmt: skip
        pp.create_gen(
            net, bus, float(0.8 * sn), 1.0, vn_kv=rated, sn_mva=float(sn * rng.uniform(0.8, 1.0)), xdss_pu=float(rng.uniform(0.12, 0.25)),
            rdss_ohm=float(rng.uniform(0.001, 0.02)), cos_phi=float(rng.uniform(0.8, 0.95)), pg_percent=float(rng.choice([0.0, 5.0, 7.5])),
            power_station_trafo=trafo,
        )  # fmt: skip
        at.append(bus)
        if rng.random() < 0.4:  # the auxiliaries of the unit: a transformer at the generator's bus, a motor behind it
            aux = pp.create_bus(net, 6.0)
            zero = {}
            if zero_sequence:
                zero = dict(
                    vector_group="Dyn", shift_degree=150.0, vk0_percent=7.0, vkr0_percent=0.8, mag0_percent=100.0, mag0_rx=0.0,
                    si0_hv_partial=0.5, xn_ohm=0.0, rn_ohm=0.0,
                )  # fmt: skip
            pp.create_transformer_from_parameters(
                net, bus, aux, sn_mva=float(rng.uniform(5, 16)), vn_hv_kv=rated, vn_lv_kv=6.3, vk_percent=float(rng.uniform(6, 10)),
                vkr_percent=float(rng.uniform(0.5, 1.0)), pfe_kw=0.0, i0_percent=0.0, **zero,
            )  # fmt: skip
            pp.create_motor(
                net, aux, pn_mech_mw=float(rng.uniform(0.5, 4.0)), cos_phi=0.9, cos_phi_n=float(rng.uniform(0.8, 0.9)),
                efficiency_n_percent=float(rng.uniform(93, 97)), lrc_pu=float(rng.uniform(4, 7)), rx=float(rng.uniform(0.1, 0.3)), vn_kv=6.0,
            )  # fmt: skip
    return at


def random_net(seed, what=()):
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
    # What `what` adds comes last and from a stream of its own: everything
    # above is the same with it and without it.
    if "power station units" in what:
        add_power_station_units(net, np.random.default_rng([seed, 3]), hv)
    return net, options
