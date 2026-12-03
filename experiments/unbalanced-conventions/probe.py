"""How pandapower computes unbalanced faults: closed forms checked against its outputs.

Each check builds a small network, runs pandapower.shortcircuit.calc_sc and
compares what it writes with a closed form. Nothing here reads pandapower's
source; the closed forms are the hypotheses, and a check that passes to
1e-9 is taken as the convention. Run with the pinned virtualenv:

    python experiments/unbalanced-conventions/probe.py

It prints one line per check and exits with 1 if any fails.
"""

from __future__ import annotations

import math
import sys
import warnings

import pandapower as pp
import pandapower.shortcircuit as sc

warnings.filterwarnings("ignore")
SQ3 = math.sqrt(3.0)
FAILED: list[str] = []


def check(name: str, got: complex | float, expected: complex | float, tol: float = 1e-9) -> None:
    ok = abs(got - expected) <= tol * max(1.0, abs(expected))
    print(f"{'ok  ' if ok else 'FAIL'} {name}: pandapower {got:.12g}, closed form {expected:.12g}")
    if not ok:
        FAILED.append(name)


def par(*impedances: complex) -> complex:
    return 1 / sum(1 / z for z in impedances)


def feeder(un: float, s: float, rx: float, x0x: float, r0x0: float, c: float = 1.1) -> tuple[complex, complex]:
    """Positive- and zero-sequence impedance of an external grid in ohm."""
    z = c * un * un / s
    x = z / math.hypot(1.0, rx)
    return complex(rx * x, x), complex(r0x0 * x0x * x, x0x * x)


def bus_sc(net, bus: int, fault: str, **kw):
    sc.calc_sc(net, fault=fault, bus=bus, **kw)
    return net.res_bus_sc.loc[bus]


def external_grid() -> None:
    net = pp.create_empty_network(sn_mva=100)
    b = pp.create_bus(net, 110)
    pp.create_ext_grid(net, b, s_sc_max_mva=1000, rx_max=0.1, r0x0_max=0.2, x0x_max=1.5)
    z1, z0 = feeder(110, 1000, 0.1, 1.5, 0.2)
    check("ext_grid 2ph = c Un / |2 Z1|", bus_sc(net, b, "2ph").ikss_ka, 1.1 * 110 / abs(2 * z1))
    r = bus_sc(net, b, "1ph")
    check("ext_grid 1ph = sqrt3 c Un / |2 Z1 + Z0|", r.ikss_ka, SQ3 * 1.1 * 110 / abs(2 * z1 + z0))
    check("ext_grid Z0 = r0x0 x0x X1 + j x0x X1", complex(r.rk0_ohm, r.xk0_ohm), z0)
    check("ext_grid 2ph skss = Un Ik2 / sqrt3", bus_sc(net, b, "2ph").skss_mw, 110 * 1.1 * 110 / abs(2 * z1) / SQ3)


def lines() -> None:
    for c0 in (0.0, 300.0):
        for case in ("max", "min"):
            net = pp.create_empty_network(sn_mva=100)
            a, b = pp.create_bus(net, 20), pp.create_bus(net, 20)
            pp.create_ext_grid(net, a, s_sc_max_mva=300, rx_max=0.1, r0x0_max=0.2, x0x_max=1.5, s_sc_min_mva=200, rx_min=0.12)
            net.ext_grid["x0x_min"] = 2.0
            net.ext_grid["r0x0_min"] = 0.3
            pp.create_line_from_parameters(net, a, b, 10, 0.2, 0.35, 10, 0.5, r0_ohm_per_km=0.6, x0_ohm_per_km=1.2,
                                           c0_nf_per_km=c0, g0_us_per_km=0.0, endtemp_degree=80)
            c = 1.1 if case == "max" else 1.0
            g1, g0 = feeder(20, 300, 0.1, 1.5, 0.2) if case == "max" else feeder(20, 200, 0.12, 2.0, 0.3, c=1.0)
            k = 1 + 0.004 * 60 if case == "min" else 1.0
            l1, l0 = complex(2 * k, 3.5), complex(6 * k, 12)
            y = 1j * 2 * math.pi * 50 * c0 * 1e-9 * 10 / 2
            z0 = par(par(g0, 1 / y) + l0, 1 / y) if c0 else g0 + l0
            r = bus_sc(net, b, "1ph", case=case)
            check(f"line c0={c0:g} {case}: 1ph with R0 by temperature, c0 as a pi section", r.ikss_ka,
                  SQ3 * c * 20 / abs(2 * (g1 + l1) + z0))
            net.line["g0_us_per_km"] = 50.0
            check(f"line c0={c0:g} {case}: g0 left out", bus_sc(net, b, "1ph", case=case).ikss_ka, r.ikss_ka)


def transformer(vector_group: str, bus: str, xn: float = 0.0, rn: float = 0.0, si0: float = 0.9,
                mag0: float = 100.0, mag0_rx: float = 0.0, vhr: float = 110.0, vlr: float = 20.0) -> complex:
    """Z0 in ohm that pandapower sees at the HV or LV bus of a 40 MVA transformer between 110 and 20 kV buses."""
    net = pp.create_empty_network(sn_mva=100)
    hv, lv = pp.create_bus(net, 110), pp.create_bus(net, 20)
    pp.create_ext_grid(net, hv, s_sc_max_mva=2000, rx_max=0.1, r0x0_max=0.2, x0x_max=1.5)
    pp.create_transformer_from_parameters(net, hv, lv, 40, vhr, vlr, 0.5, 12.0, 30, 0.1, vector_group=vector_group,
                                          vk0_percent=11.0, vkr0_percent=0.6, mag0_percent=mag0, mag0_rx=mag0_rx,
                                          si0_hv_partial=si0, xn_ohm=xn, rn_ohm=rn)
    r = bus_sc(net, hv if bus == "hv" else lv, "1ph")
    return complex(r.rk0_ohm, r.xk0_ohm)


def transformers() -> None:
    zb_hv, zb_lv = 110**2 / 40, 20**2 / 40
    kt = 0.95 * 1.1 / (1 + 0.6 * math.sqrt(0.12**2 - 0.005**2))
    z0 = complex(0.006, math.sqrt(0.11**2 - 0.006**2))  # pu on the rating
    zk = kt * z0
    _, g0 = feeder(110, 2000, 0.1, 1.5, 0.2)
    g0 = g0 / zb_hv
    for xn, rn in ((0.0, 0.0), (5.0, 20.0)):
        zn = complex(rn, xn)
        zm = 1.0 * abs(z0) * 1j  # mag0 = 100 %, mag0_rx = 0
        check(f"YNd HV ZN={zn}: K_T z0 + 3 ZN", transformer("YNd", "hv", xn, rn) / zb_hv,
              par(g0, zk + 3 * zn / zb_hv))
        check(f"Dyn LV ZN={zn}: K_T z0 + 3 ZN", transformer("Dyn", "lv", xn, rn) / zb_lv, zk + 3 * zn / zb_lv)
        check(f"YNy HV ZN={zn}: K_T z0 + Zm0 + 3 ZN", transformer("YNy", "hv", xn, rn) / zb_hv,
              par(g0, zk + zm + 3 * zn / zb_hv))
        check(f"Yyn LV ZN={zn}: K_T z0 + Zm0 + 3 ZN", transformer("Yyn", "lv", xn, rn) / zb_lv, zk + zm + 3 * zn / zb_lv)
        check(f"ZNd HV ZN={zn}: si0 K_T z0 + 3 ZN", transformer("ZNd", "hv", xn, rn) / zb_hv,
              par(g0, 0.9 * zk + 3 * zn / zb_hv))
        # YNyn: a T, 3 ZN on the HV base split as the leakage is
        legs = zk + 3 * zn / zb_hv
        check(f"YNyn HV ZN={zn}: T, LV open", transformer("YNyn", "hv", xn, rn) / zb_hv, par(g0, 0.9 * legs + zm))
        check(f"YNyn LV ZN={zn}: T, HV fed", transformer("YNyn", "lv", xn, rn) / zb_lv,
              0.1 * legs + par(zm, 0.9 * legs + g0))
    zm = 0.5 * abs(z0) * complex(0.5, 1) / math.hypot(1, 0.5)
    check("Yyn LV, mag0 50 %, mag0_rx 0.5: Zm0 = mag0 |z0| (rx + j)/sqrt(1 + rx^2)",
          transformer("Yyn", "lv", mag0=50.0, mag0_rx=0.5) / zb_lv, zk + zm)
    for group in ("Yy", "Yd", "Dy", "Dd", "YNd"):
        check(f"{group} LV: no zero-sequence path", float(abs(transformer(group, "lv")) == math.inf), 1.0)


def off_nominal_ratings() -> None:
    """Rated voltages other than the buses' nominal ones (110/20 kV)."""
    kt = 0.95 * 1.1 / (1 + 0.6 * math.sqrt(0.12**2 - 0.005**2))
    z0 = complex(0.006, math.sqrt(0.11**2 - 0.006**2))
    zk = kt * z0
    zm = abs(z0) * 1j
    _, g0 = feeder(110, 2000, 0.1, 1.5, 0.2)  # ohm
    zn = complex(20.0, 5.0)
    for vhr, vlr in ((115.0, 21.0), (121.0, 19.0)):
        zb_hv, zb_lv = vhr**2 / 40, vlr**2 / 40  # bases of the rating
        check(f"YNd {vhr:g}/{vlr:g} kV HV: K_T z0 on the rating of its side, 3 ZN in ohm",
              transformer("YNd", "hv", zn.imag, zn.real, vhr=vhr, vlr=vlr), par(g0, zk * zb_hv + 3 * zn))
        check(f"Dyn {vhr:g}/{vlr:g} kV LV: K_T z0 on the rating of its side, 3 ZN in ohm",
              transformer("Dyn", "lv", zn.imag, zn.real, vhr=vhr, vlr=vlr), zk * zb_lv + 3 * zn)
        # YNyn: the T on the rating, the ideal transformer at the rated ratio; 3 ZN counts as 3 ZN t^2
        # with t = (vhr/110)/(vlr/20), the ratio pandapower puts on the branch
        t2 = ((vhr / 110) / (vlr / 20)) ** 2
        legs = zk + 3 * zn * t2 / zb_hv
        g = g0 / zb_hv
        check(f"YNyn {vhr:g}/{vlr:g} kV HV: 3 ZN t^2 in the legs",
              transformer("YNyn", "hv", zn.imag, zn.real, vhr=vhr, vlr=vlr) / zb_hv, par(g, 0.9 * legs + zm))
        check(f"YNyn {vhr:g}/{vlr:g} kV LV: 3 ZN t^2 in the legs",
              transformer("YNyn", "lv", zn.imag, zn.real, vhr=vhr, vlr=vlr) / zb_lv,
              0.1 * legs + par(zm, 0.9 * legs + g))


def sources() -> None:
    def net_with(add):
        net = pp.create_empty_network(sn_mva=100)
        b = [pp.create_bus(net, 10) for _ in range(3)]
        pp.create_ext_grid(net, b[0], s_sc_max_mva=200, rx_max=0.1, r0x0_max=0.2, x0x_max=1.5)
        pp.create_line_from_parameters(net, b[0], b[1], 2, 0.2, 0.35, 0, 0.5, r0_ohm_per_km=0.6, x0_ohm_per_km=1.2, c0_nf_per_km=0)
        pp.create_line_from_parameters(net, b[1], b[2], 3, 0.3, 0.30, 0, 0.5, r0_ohm_per_km=0.9, x0_ohm_per_km=1.0, c0_nf_per_km=0)
        add(net, b)
        return net, b

    g1, g0 = feeder(10, 200, 0.1, 1.5, 0.2)
    z1 = g1 + complex(0.4, 0.7) + complex(0.9, 0.9)
    z0 = g0 + complex(1.2, 2.4) + complex(2.7, 3.0)
    transfer = g1 + complex(0.4, 0.7)
    current = 1.2 * 10 / (SQ3 * 10)
    added = abs(transfer * current / z1)
    net, b = net_with(lambda net, b: pp.create_sgen(net, b[1], 5, sn_mva=10, k=1.2, generator_type="current_source"))
    check("current source, 3ph: + |Z1_kj I_j / Z1_kk|", bus_sc(net, b[2], "3ph").ikss_ka, 1.1 * 10 / SQ3 / abs(z1) + added)
    check("current source, 2ph: + the same", bus_sc(net, b[2], "2ph").ikss_ka, 1.1 * 10 / abs(2 * z1) + added)
    check("current source, 1ph: + the same", bus_sc(net, b[2], "1ph").ikss_ka, SQ3 * 1.1 * 10 / abs(2 * z1 + z0) + added)
    net, b = net_with(lambda net, b: pp.create_gen(net, b[2], 5, sn_mva=10, vn_kv=10.5, xdss_pu=0.15, rdss_ohm=0.05, cos_phi=0.8))
    r = bus_sc(net, b[2], "1ph")
    check("generator: zero sequence (1 + j) 1000 Un^2 ohm to earth", complex(r.rk0_ohm, r.xk0_ohm), par(z0, complex(1e3, 1e3) * 10**2))
    zg1 = complex(r.rk_ohm, r.xk_ohm)
    check("generator: Z2 = Z1 with K_G", bus_sc(net, b[2], "2ph").ikss_ka, 1.1 * 10 / abs(2 * zg1))
    for un, base in ((20.0, 50.0), (0.4, 1.0)):
        # the same in ohm whatever the base power of the network
        net2 = pp.create_empty_network(sn_mva=base)
        a2, b2 = pp.create_bus(net2, un), pp.create_bus(net2, un)
        pp.create_ext_grid(net2, a2, s_sc_max_mva=200, rx_max=0.1, r0x0_max=0.2, x0x_max=1.5)
        pp.create_line_from_parameters(net2, a2, b2, 1, 0.2, 0.3, 0, 0.5, r0_ohm_per_km=0.6, x0_ohm_per_km=0.9, c0_nf_per_km=0)
        r2 = bus_sc(net2, b2, "1ph")
        passive = complex(r2.rk0_ohm, r2.xk0_ohm)
        pp.create_gen(net2, b2, 1, sn_mva=2, vn_kv=un, xdss_pu=0.15, rdss_ohm=0.001, cos_phi=0.8)
        r2 = bus_sc(net2, b2, "1ph")
        check(f"generator at {un:g} kV, sn_mva {base:g}: zero sequence (1 + j) 1000 Un^2 ohm",
              complex(r2.rk0_ohm, r2.xk0_ohm), par(passive, complex(1e3, 1e3) * un**2))
    net, b = net_with(lambda net, b: pp.create_motor(net, b[2], pn_mech_mw=4, cos_phi=0.85, efficiency_percent=95, lrc_pu=6,
                                                      rx=0.1, vn_kv=10, cos_phi_n=0.86, efficiency_n_percent=96))
    r = bus_sc(net, b[2], "1ph")
    zm1 = complex(r.rk_ohm, r.xk_ohm)
    check("motor: Z2 = Z1, zero sequence open", r.ikss_ka, SQ3 * 1.1 * 10 / abs(2 * zm1 + z0))


def converters_in_phase() -> None:
    """Two converters: in a three-phase fault each current has the angle
    -arg Z_jj (or current_angle_degree); in an unbalanced one they are in
    phase, the given angles left aside."""
    def net_with(angles=None):
        net = pp.create_empty_network(sn_mva=100)
        b = [pp.create_bus(net, 10) for _ in range(4)]
        pp.create_ext_grid(net, b[0], s_sc_max_mva=200, rx_max=0.1, r0x0_max=0.2, x0x_max=1.5)
        for f, t, length, r, x, r0, x0 in ((0, 1, 2, 0.2, 0.35, 0.6, 1.2), (1, 2, 3, 0.6, 0.1, 0.9, 1.0), (1, 3, 4, 0.05, 0.6, 0.3, 2.5)):
            pp.create_line_from_parameters(net, b[f], b[t], length, r, x, 0, 0.5, r0_ohm_per_km=r0, x0_ohm_per_km=x0, c0_nf_per_km=0)
        pp.create_sgen(net, b[2], 5, sn_mva=10, k=1.2, generator_type="current_source")
        pp.create_sgen(net, b[3], 5, sn_mva=20, k=1.1, generator_type="current_source")
        if angles is not None:
            net.sgen["current_angle_degree"] = list(angles)
        return net, b

    g1, g0 = feeder(10, 200, 0.1, 1.5, 0.2)
    common1, common0 = g1 + complex(0.4, 0.7), g0 + complex(1.2, 2.4)
    z1 = {2: common1 + complex(1.8, 0.3), 3: common1 + complex(0.2, 2.4)}
    z0 = common0 + complex(2.7, 3.0)
    current = {2: 1.2 * 10 / (SQ3 * 10), 3: 1.1 * 20 / (SQ3 * 10)}
    transfer = {2: z1[2], 3: common1}  # Z_2j
    zf = complex(0.7, 0.4)
    for angles in (None, (0.0, -90.0)):
        net, b = net_with(angles)
        own = {j: -math.atan2(z1[j].imag, z1[j].real) for j in (2, 3)} if angles is None else \
              {j: math.radians(a) for j, a in zip((2, 3), angles)}
        given = abs(sum(transfer[j] * current[j] * complex(math.cos(own[j]), math.sin(own[j])) for j in (2, 3))) / abs(z1[2] + zf)
        in_phase = abs(sum(transfer[j] * current[j] for j in (2, 3))) / abs(z1[2] + zf)
        zk = z1[2] + zf
        label = "own angles" if angles is None else "current_angle_degree"
        check(f"two converters, 3ph, {label}", bus_sc(net, b[2], "3ph", r_fault_ohm=0.7, x_fault_ohm=0.4).ikss_ka,
              1.1 * 10 / SQ3 / abs(zk) + given)
        check(f"two converters, 2ph: in phase, {label} left aside", bus_sc(net, b[2], "2ph", r_fault_ohm=0.7, x_fault_ohm=0.4).ikss_ka,
              1.1 * 10 / abs(2 * zk) + in_phase)
        check(f"two converters, 1ph: in phase, {label} left aside", bus_sc(net, b[2], "1ph", r_fault_ohm=0.7, x_fault_ohm=0.4).ikss_ka,
              SQ3 * 1.1 * 10 / abs(2 * zk + z0 + zf) + in_phase)


def edges() -> None:
    """What the other checks leave open."""
    kt = 0.95 * 1.1 / (1 + 0.6 * math.sqrt(0.12**2 - 0.005**2))
    z0 = complex(0.006, math.sqrt(0.11**2 - 0.006**2))
    _, g0 = feeder(110, 2000, 0.1, 1.5, 0.2)
    zn = complex(20.0, 5.0)

    def network(group, vhr=110.0, vlr=20.0, parallel=1, **kw):
        net = pp.create_empty_network(sn_mva=100)
        hv, lv = pp.create_bus(net, 110), pp.create_bus(net, 20)
        pp.create_ext_grid(net, hv, s_sc_max_mva=2000, rx_max=0.1, r0x0_max=0.2, x0x_max=1.5, s_sc_min_mva=1500, rx_min=0.1)
        net.ext_grid["x0x_min"], net.ext_grid["r0x0_min"] = 1.5, 0.2
        pp.create_transformer_from_parameters(net, hv, lv, 40, vhr, vlr, 0.5, 12.0, 30, 0.1, vector_group=group, vk0_percent=11.0,
                                              vkr0_percent=0.6, mag0_percent=100, mag0_rx=0, si0_hv_partial=0.9, parallel=parallel, **kw)
        return net, hv, lv

    def z0_at(net, bus, **kw):
        r = bus_sc(net, bus, "1ph", **kw)
        return complex(r.rk0_ohm, r.xk0_ohm)

    # transformers in parallel: z0 and Zm0 divided, the neutral impedance not
    net, hv, lv = network("Dyn", parallel=2, xn_ohm=5, rn_ohm=20)
    check("Dyn, two in parallel: K_T z0 / 2 + 3 ZN", z0_at(net, lv), kt * z0 * 10 / 2 + 3 * zn)
    net, hv, lv = network("YNyn", parallel=2, xn_ohm=5, rn_ohm=20)
    legs = (kt * z0 / 2 + 3 * zn / (110**2 / 40))
    check("YNyn, two in parallel: legs K_T z0 / 2 + 3 ZN / Zb, Zm0 / 2", z0_at(net, lv) / 10,
          0.1 * legs + par(abs(z0) * 0.5j, 0.9 * legs + g0 / (110**2 / 40)))
    # ZNd with rated voltages off the nominal ones: the leakage on the base of the low-voltage side
    net, hv, lv = network("ZNd", 115, 21, xn_ohm=5, rn_ohm=20)
    check("ZNd 115/21 kV: si0 K_T z0 (Ur_lv/Un_lv)^2 Un_hv^2 / Sr + 3 ZN", z0_at(net, hv),
          par(g0, 0.9 * kt * z0 * (21 / 20) ** 2 * 110**2 / 40 + 3 * zn))
    # the lowest currents: K_T not on z0, as not on z1
    net, hv, lv = network("Dyn")
    check("Dyn, lowest currents: z0 without K_T", z0_at(net, lv, case="min"), z0 * 10)
    # a generator: the nominal voltage of its bus, not its own
    net, hv, lv = network("Dyn")
    pp.create_gen(net, lv, p_mw=10, vn_kv=21.0, sn_mva=20, xdss_pu=0.2, rdss_ohm=0.05, cos_phi=0.85)
    check("generator rated 21 kV at a 20 kV bus: (1 + j) 1000 (20 kV)^2", z0_at(net, lv), par(kt * z0 * 10, complex(4e5, 4e5)))
    # a part without a path to earth, with a converter in it
    net, hv, lv = network("YNd")
    passive = bus_sc(net, lv, "1ph")
    check("behind YNd: Z0 infinite", float(passive.rk0_ohm == math.inf and passive.xk0_ohm == math.inf), 1.0)
    check("behind YNd: no current from the voltage source", passive.ikss_ka, 0.0)
    pp.create_sgen(net, lv, 5, sn_mva=10, k=1.2, generator_type="current_source")
    check("behind YNd, a converter at the fault: its own current", bus_sc(net, lv, "1ph").ikss_ka, 10 * 1.2 / (SQ3 * 20))
    # lines: c0 times the number of systems; a switch impedance as in the positive sequence;
    # an open end keeps its half of c0
    net = pp.create_empty_network(sn_mva=100)
    a, b, c = pp.create_bus(net, 20), pp.create_bus(net, 20), pp.create_bus(net, 20)
    pp.create_ext_grid(net, a, s_sc_max_mva=300, rx_max=0.1, r0x0_max=0.2, x0x_max=1.5)
    pp.create_line_from_parameters(net, a, b, 10, 0.2, 0.35, 10, 0.5, r0_ohm_per_km=0.6, x0_ohm_per_km=1.2, c0_nf_per_km=300, parallel=2)
    _, q0 = feeder(20, 300, 0.1, 1.5, 0.2)
    y = 2j * math.pi * 50 * 300e-9 * 10 / 2 * 2
    seen = par(par(q0, 1 / y) + complex(6, 12) / 2, 1 / y)
    check("line, two systems: c0 doubled, z0 halved", z0_at(net, b), seen)
    spur = pp.create_line_from_parameters(net, b, c, 5, 0.2, 0.35, 10, 0.5, r0_ohm_per_km=0.6, x0_ohm_per_km=1.2, c0_nf_per_km=300)
    pp.create_switch(net, c, spur, et="l", closed=False)
    half = 2j * math.pi * 50 * 300e-9 * 5 / 2
    check("line open at one end: its half of c0 there, behind z0", z0_at(net, b),
          1 / (1 / seen + half + 1 / (complex(3, 6) + 1 / half)))
    net = pp.create_empty_network(sn_mva=100)
    a, b = pp.create_bus(net, 20), pp.create_bus(net, 20)
    pp.create_ext_grid(net, a, s_sc_max_mva=300, rx_max=0.1, r0x0_max=0.2, x0x_max=1.5)
    pp.create_switch(net, a, b, et="b", z_ohm=0.5)
    switch = 0.5 * complex(2, 1) / math.sqrt(5)  # R/X = 2
    check("switch with an impedance: the same in the zero sequence", z0_at(net, b), q0 + switch)


def fault_impedance() -> None:
    net = pp.create_empty_network(sn_mva=100)
    hv, lv = pp.create_bus(net, 110), pp.create_bus(net, 20)
    pp.create_ext_grid(net, hv, s_sc_max_mva=2000, rx_max=0.1, r0x0_max=0.2, x0x_max=1.5)
    pp.create_transformer_from_parameters(net, hv, lv, 40, 110, 20, 0.5, 12.0, 30, 0.1, vector_group="Dyn", vk0_percent=11.0,
                                          vkr0_percent=0.6, mag0_percent=100, mag0_rx=0, si0_hv_partial=0.9)
    zf = complex(0.5, 0.3)
    bolted = bus_sc(net, lv, "1ph")
    z1, z0 = complex(bolted.rk_ohm, bolted.xk_ohm), complex(bolted.rk0_ohm, bolted.xk0_ohm)
    r = bus_sc(net, lv, "1ph", r_fault_ohm=0.5, x_fault_ohm=0.3)
    check("fault impedance, 1ph: Z1 + Z2 + Z0 + 3 Zf", r.ikss_ka, SQ3 * 1.1 * 20 / abs(2 * z1 + z0 + 3 * zf))
    check("fault impedance, 1ph: rk0 + j xk0 = Z0 + Zf", complex(r.rk0_ohm, r.xk0_ohm), z0 + zf)
    r = bus_sc(net, lv, "2ph", r_fault_ohm=0.5, x_fault_ohm=0.3)
    check("fault impedance, 2ph: 2 (Z1 + Zf), not Z1 + Z2 + Zf", r.ikss_ka, 1.1 * 20 / abs(2 * (z1 + zf)))


if __name__ == "__main__":
    print(f"pandapower {pp.__version__}")
    for probe in (external_grid, lines, transformers, off_nominal_ratings, sources, converters_in_phase, edges, fault_impedance):
        probe()
    print(f"{len(FAILED)} failed" if FAILED else "all checks pass")
    sys.exit(1 if FAILED else 0)
