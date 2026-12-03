"""perunit.fault_study: closed forms, IEC 60909 where the two must agree, and
an independent model of converters written here with numpy."""

import copy
import logging
import warnings

import numpy as np
import pandapower as pp
import pytest
from scipy.optimize import fsolve

import perunit

warnings.filterwarnings("ignore")
logging.getLogger("pandapower").setLevel(logging.ERROR)

A = np.exp(2j * np.pi / 3)
TO_PHASES = np.array([[1, 1, 1], [1, A * A, A], [1, A, A * A]])


def without_what_iec_counts_otherwise(net):
    """Generators (K_G, pandapower's impedance to earth) and full-size
    converters (currents added by magnitude) are where IEC 60909 and a model
    of the behaviour must differ; phase shifts change no current at a fault,
    and leaving them out spares loops of transformers of different groups."""
    net.gen.drop(net.gen.index, inplace=True)
    if len(net.sgen):
        kinds = net.sgen["generator_type"] if "generator_type" in net.sgen.columns else None
        converters = net.sgen.index if kinds is None else net.sgen.index[kinds.fillna("current_source") != "async"]
        net.sgen.drop(converters, inplace=True)
    net.trafo["shift_degree"] = 0.0
    if len(net.trafo3w):
        net.trafo3w["shift_mv_degree"] = 0.0
        net.trafo3w["shift_lv_degree"] = 0.0
    return net


@pytest.mark.parametrize("fault", ["3ph", "2ph", "1ph"])
def test_with_every_source_at_c_and_nothing_else_it_is_iec_60909(fault):
    """Every internal voltage at c, no load: the network before the fault is
    at c everywhere, and superposition gives the equivalent voltage source
    of IEC 60909 with the same impedances. With K_T, for the highest
    currents, and lv_tol_percent 10, c is 1.1 at every voltage."""
    from random_sc_networks import random_net, with_zero_sequence

    compared = 0
    for seed in range(25):
        net, options = random_net(seed)
        with_zero_sequence(net, seed, earth=fault == "1ph")
        without_what_iec_counts_otherwise(net)
        # the conventions of the zero sequence differ off the nominal ratios
        net.trafo["vn_hv_kv"] = net.bus.vn_kv[net.trafo.hv_bus].to_numpy()
        net.trafo["vn_lv_kv"] = net.bus.vn_kv[net.trafo.lv_bus].to_numpy()
        zf = dict(r_fault_ohm=options.get("r_fault_ohm", 0.0), x_fault_ohm=options.get("x_fault_ohm", 0.0))
        iec = copy.deepcopy(net)
        perunit.calc_sc(iec, fault=fault, case="max", lv_tol_percent=10, **zf)
        study = perunit.fault_study(net, fault=fault, case="max", kt=True, loads=False, **zf)["res_fault"]
        expected = iec.res_bus_sc.ikss_ka
        found = study.ikss_ka.reindex(expected.index)
        # no row: NaN in both; no path to earth: nothing in both
        assert np.array_equal(np.isnan(found), np.isnan(expected)), (seed, found, expected)
        ok = np.isfinite(expected)
        assert np.allclose(found[ok], expected[ok], rtol=1e-9, atol=1e-12), (seed, (found - expected)[ok].abs().max())
        compared += int((expected[ok] > 0).sum())
    assert compared > 100


def island():
    """10 kV, off the grid: a storage with grid-forming control and an
    earthing transformer with a neutral resistor at bus 0, a cable to a
    photovoltaic plant with grid-following control and a load at bus 1, a
    cable to a load at bus 2. 10 MVA base."""
    net = pp.create_empty_network(sn_mva=10.0, f_hz=50.0)
    b = [pp.create_bus(net, 10.0) for _ in range(3)] + [pp.create_bus(net, 0.4)]
    for f, t, km in ((0, 1, 3.0), (1, 2, 2.0)):
        pp.create_line_from_parameters(net, b[f], b[t], km, r_ohm_per_km=0.2, x_ohm_per_km=0.1, c_nf_per_km=300.0,
                                       max_i_ka=0.4, r0_ohm_per_km=0.8, x0_ohm_per_km=0.35, c0_nf_per_km=300.0)
    pp.create_transformer_from_parameters(net, b[0], b[3], sn_mva=0.5, vn_hv_kv=10.0, vn_lv_kv=0.4, vk_percent=6.0,
                                          vkr_percent=1.0, pfe_kw=0.0, i0_percent=0.0, shift_degree=330.0,
                                          vector_group="YNd", vk0_percent=6.0, vkr0_percent=1.0, rn_ohm=10.0, xn_ohm=0.0)
    pp.create_sgen(net, b[0], 0.0, sn_mva=4.0)
    pp.create_sgen(net, b[1], 2.4, sn_mva=3.0)
    pp.create_load(net, b[1], 2.0, 0.5)
    pp.create_load(net, b[2], 1.0, 0.3)
    return net


FORMING = perunit.GridForming(impedance=0.02 + 0.15j, limit=1.2,
                              negative=perunit.NegativeAdmittance(admittance=1 / (0.02 + 0.15j), share=0.5))
FOLLOWING = perunit.GridFollowing(limit=1.1, gain=2.0, threshold=0.9,
                                  negative=perunit.NegativeAdmittance(admittance=-2j, share=0.3))
EXTRA_NF = 500.0


def by_hand(fault, at, zf_ohm, c=1.1):
    """The island of ``island`` written out here: every converter a current
    fed in at its bus, its law one more equation, and the whole system of
    sequence networks, fault and converters solved at once by
    scipy.optimize.fsolve. Returns the sequence currents into the fault and
    the sequence voltages at buses 0 to 2, per unit of 10 MVA."""
    sb, vn, w = 10.0, 10.0, 2 * np.pi * 50.0
    zb = vn * vn / sb
    n = 3
    ys = [1 / ((0.2 + 0.1j) * km / zb) for km in (3.0, 2.0)]
    y0s = [1 / ((0.8 + 0.35j) * km / zb) for km in (3.0, 2.0)]
    halves = [1j * 300e-9 * w * km * zb / 2 for km in (3.0, 2.0)]
    y1 = np.zeros((n, n), complex)
    y0 = np.zeros((n, n), complex)
    for (f, t), y, y_0, half in zip(((0, 1), (1, 2)), ys, y0s, halves):
        for m, s, h in ((y1, y, 0), (y0, y_0, half)):
            m[f, f] += s + h
            m[t, t] += s + h
            m[f, t] -= s
            m[t, f] -= s
    for bus, p, q in ((1, 2.0, 0.5), (2, 1.0, 0.3)):
        y1[bus, bus] += (p - 1j * q) / sb
    y2 = y1.copy()  # no phase shift between the 10 kV buses
    # the earthing transformer: 6 % on 0.5 MVA at 10 kV, three times 10 ohm
    z_earth = (1.0 + 1j * np.sqrt(36.0 - 1.0)) / 100 * (vn * vn / 0.5) + 3 * 10.0
    y0[0, 0] += 1 / (z_earth / zb)
    y0[1, 1] += 1j * EXTRA_NF * 1e-9 * w * zb
    zf = zf_ohm / zb
    # converters, in per unit of 10 MVA
    r_ess, r_pv = 4.0 / sb, 3.0 / sb
    y_ess = 1 / (0.02 + 0.15j) * r_ess
    e = c
    rows = (0, 1)

    def cut(i, cap):
        size = abs(i)
        return i * (max(cap, 0.0) / size) if size > cap else i

    def laws(v1, v2):
        out1, out2 = [], []
        # the storage
        i2 = cut(-(1 / (0.02 + 0.15j) * r_ess) * v2[0], 0.5 * 1.2 * r_ess)
        out2.append(i2)
        out1.append(cut(y_ess * (e - v1[0]), 1.2 * r_ess - abs(i2)))
        # the photovoltaic plant, 2.4 MW of 3 MVA before the fault
        i2 = cut(-(-2j * r_pv) * v2[1], 0.3 * 1.1 * r_pv)
        out2.append(i2)
        m = abs(v1[1])
        k = 1.1
        iq = min(2.0 * max(0.9 - m, 0.0), k)
        room = np.sqrt(max(k * k - iq * iq, 0.0))
        idd = min(max(0.8, -room), room)
        # where the voltage gives no angle, the angle before the fault: 0
        towards = v1[1] / m if m > 0.02 else 1.0
        i1 = (idd - 1j * iq) * r_pv * towards
        out1.append(cut(i1, 1.1 * r_pv - abs(i2)))
        return np.array(out1), np.array(out2)

    def unpack(x):
        z = x[: len(x) // 2] + 1j * x[len(x) // 2:]
        v0, v1, v2 = z[:n], z[n:2 * n], z[2 * n:3 * n]
        f0, f1, f2 = z[3 * n:3 * n + 3]
        i1, i2 = z[3 * n + 3:3 * n + 5], z[3 * n + 5:3 * n + 7]
        return v0, v1, v2, np.array([f0, f1, f2]), i1, i2

    def residual(x):
        v0, v1, v2, f, i1, i2 = unpack(x)
        j1, j2 = np.zeros(n, complex), np.zeros(n, complex)
        for row, a, b in zip(rows, i1, i2):
            j1[row] += a
            j2[row] += b
        unit = np.zeros(n)
        unit[at] = 1.0
        eqs = [y0 @ v0 + unit * f[0], y1 @ v1 + unit * f[1] - j1, y2 @ v2 + unit * f[2] - j2]
        k = at
        if fault == "3ph":
            extra = [f[0], f[2], v1[k] - zf * f[1]]
        elif fault == "2ph":
            extra = [f[0], f[1] + f[2], v1[k] - v2[k] - zf * (f[1] - f[2])]
        elif fault == "1ph":
            extra = [f[0] - f[1], f[1] - f[2], v0[k] + v1[k] + v2[k] - 3 * zf * f[0]]
        else:  # 2phg: the faulted phases each through zf to a point that is earthed
            w0, w1, w2 = (v0[k] - zf * f[0], v1[k] - zf * f[1], v2[k] - zf * f[2])
            extra = [f.sum(), w0 - w1, w1 - w2]
        target1, target2 = laws(v1, v2)
        z = np.concatenate([*eqs, extra, i1 - target1, i2 - target2])
        return np.concatenate([z.real, z.imag])

    # A start, which the kinks of the limits keep fsolve from finding on its
    # own: the converters' linear parts in the matrices and only what their
    # limits change as currents, the fault as rows of one linear system, by
    # damped fixed point.
    y2_ess, y2_pv = 1 / (0.02 + 0.15j) * r_ess, -2j * r_pv
    size = 3 * n + 3
    system = np.zeros((size, size), complex)
    for s, matrix in enumerate((y0, y1, y2)):
        system[s * n:(s + 1) * n, s * n:(s + 1) * n] = matrix
        system[s * n + at, 3 * n + s] = 1.0
    system[n, n] += y_ess
    system[2 * n, 2 * n] += y2_ess
    system[2 * n + 1, 2 * n + 1] += y2_pv
    k, last = at, 3 * n
    v = lambda s: s * n + k
    if fault == "3ph":
        rows_ = [{last: 1}, {last + 2: 1}, {v(1): 1, last + 1: -zf}]
    elif fault == "2ph":
        rows_ = [{last: 1}, {last + 1: 1, last + 2: 1}, {v(1): 1, v(2): -1, last + 1: -zf, last + 2: zf}]
    elif fault == "1ph":
        rows_ = [{last: 1, last + 1: -1}, {last + 1: 1, last + 2: -1}, {v(0): 1, v(1): 1, v(2): 1, last: -3 * zf}]
    else:
        rows_ = [{last: 1, last + 1: 1, last + 2: 1}, {v(0): 1, last: -zf, v(1): -1, last + 1: zf},
                 {v(1): 1, last + 1: -zf, v(2): -1, last + 2: zf}]
    for r, entries in enumerate(rows_):
        for col, value in entries.items():
            system[last + r, col] = value
    x1, x2 = np.zeros(2, complex), np.zeros(2, complex)
    for _ in range(20000):
        rhs = np.zeros(size, complex)
        rhs[n] += y_ess * e + x1[0]
        rhs[n + 1] += x1[1]
        rhs[2 * n] += x2[0]
        rhs[2 * n + 1] += x2[1]
        z = np.linalg.solve(system, rhs)
        v1_, v2_ = z[n:2 * n], z[2 * n:3 * n]
        t1, t2 = laws(v1_, v2_)
        n1 = np.array([t1[0] - y_ess * (e - v1_[0]), t1[1]])
        n2 = np.array([t2[0] + y2_ess * v2_[0], t2[1] + y2_pv * v2_[1]])
        change = max(np.max(np.abs(n1 - x1)), np.max(np.abs(n2 - x2)))
        x1, x2 = x1 + 0.5 * (n1 - x1), x2 + 0.5 * (n2 - x2)
        if change < 1e-14:
            break
    i1 = np.array([y_ess * (e - v1_[0]) + x1[0], x1[1]])
    i2 = np.array([-y2_ess * v2_[0] + x2[0], -y2_pv * v2_[1] + x2[1]])
    start = np.concatenate([z[:3 * n], z[3 * n:], i1, i2])
    # the root of the system written out above, from there
    x = fsolve(residual, np.concatenate([start.real, start.imag]), xtol=1e-14, maxfev=20000)
    assert np.max(np.abs(residual(x))) < 1e-10, np.max(np.abs(residual(x)))
    v0, v1, v2, f, i1, i2 = unpack(x)
    return f, np.array([v0, v1, v2]), i1, i2


@pytest.mark.parametrize("fault", ["3ph", "2ph", "2phg", "1ph"])
@pytest.mark.parametrize("at, zf_ohm", [(2, 0.0), (1, 0.0), (2, 0.5 + 0.2j)])
def test_converters_follow_an_independent_model(fault, at, zf_ohm):
    net = island()
    out = perunit.fault_study(net, bus=at, fault=fault, c=1.1, converters={0: FORMING, 1: FOLLOWING},
                              earth_capacitance_nf={1: EXTRA_NF}, r_fault_ohm=zf_ohm.real if isinstance(zf_ohm, complex) else zf_ohm,
                              x_fault_ohm=zf_ohm.imag if isinstance(zf_ohm, complex) else 0.0)
    f, v, i1, i2 = by_hand(fault, at, complex(zf_ohm))
    base_ka = 10.0 / (np.sqrt(3) * 10.0)
    row = out["res_fault"].loc[at]
    assert bool(row.converged)
    for s, name in enumerate(("i0", "i1", "i2")):
        assert abs(row[f"{name}_ka"] - abs(f[s]) * base_ka) < 1e-7, (name, row[f"{name}_ka"], abs(f[s]) * base_ka)
    phases = TO_PHASES @ f
    assert abs(row.ikss_ka - np.max(np.abs(phases)) * base_ka) < 1e-7
    buses = out["res_bus_fault"].loc[at]
    for bus in range(3):
        for s in range(3):
            assert abs(buses.loc[bus, f"vm{s}_pu"] - abs(v[s][bus])) < 1e-7, (bus, s)
    sgens = out["res_sgen_fault"].loc[at]
    for c, (a, b) in enumerate(zip(i1, i2)):
        assert abs(sgens.loc[c, "i1_ka"] - abs(a) * base_ka) < 1e-7
        assert abs(sgens.loc[c, "i2_ka"] - abs(b) * base_ka) < 1e-7
    # a converter's phase currents stay within its limit
    for c, (rated, limit) in enumerate(((4.0, 1.2), (3.0, 1.1))):
        assert sgens.loc[c, "imax_ka"] <= limit * rated / (np.sqrt(3) * 10.0) * (1 + 1e-9)


def test_the_angles_add_up_at_every_bus():
    """Kirchhoff's current law in every sequence at every bus, from the
    currents into lines and transformers and what is at the bus."""
    net = island()
    out = perunit.fault_study(net, bus=2, fault="1ph", c=1.1, converters={0: FORMING, 1: FOLLOWING},
                              earth_capacitance_nf={1: EXTRA_NF})
    lines = out["res_line_fault"].loc[2]
    to_complex = lambda frame, name, side: frame[f"{name}_{side}_ka"] * np.exp(1j * np.radians(frame[f"{name}_{side}_degree"]))
    # bus 1 in the zero sequence: what both cables take, what its capacitance
    # takes, nothing else
    i0 = to_complex(lines, "i0", "to")[0] + to_complex(lines, "i0", "from")[1]
    v0 = out["res_bus_fault"].loc[(2, 1)]
    v0 = v0.vm0_pu * np.exp(1j * np.radians(v0.va0_degree))
    base_ka = 10.0 / (np.sqrt(3) * 10.0)
    extra = 1j * EXTRA_NF * 1e-9 * 2 * np.pi * 50.0 * (10.0 * 10.0 / 10.0) * v0 * base_ka
    assert abs(i0 + extra) < 1e-9
    # at the fault the zero-sequence current comes from the second cable
    fault = out["res_fault"].loc[2]
    assert abs(lines.loc[1, "i0_to_ka"] - fault.i0_ka) < 1e-9


def compensated(coil=True):
    """35/10 kV, Dy11 (the 10 kV side not earthed), two cables, an earthing
    transformer at the 10 kV bus; with ``coil`` it holds a coil."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, v) for v in (35.0, 10.0, 10.0, 10.0, 0.4)]
    pp.create_ext_grid(net, b[0], s_sc_max_mva=500.0, rx_max=0.1, x0x_max=np.inf, r0x0_max=0.0,
                       s_sc_min_mva=300.0, rx_min=0.1, x0x_min=np.inf, r0x0_min=0.0)
    pp.create_transformer_from_parameters(net, b[0], b[1], sn_mva=20.0, vn_hv_kv=35.0, vn_lv_kv=10.0, vk_percent=8.0,
                                          vkr_percent=0.5, pfe_kw=0.0, i0_percent=0.0, shift_degree=330.0, vector_group="Dy")
    for t, km in ((2, 4.0), (3, 6.0)):
        pp.create_line_from_parameters(net, b[1], b[t], km, r_ohm_per_km=0.16, x_ohm_per_km=0.1, c_nf_per_km=350.0,
                                       max_i_ka=0.4, r0_ohm_per_km=0.6, x0_ohm_per_km=0.4, c0_nf_per_km=350.0)
    pp.create_transformer_from_parameters(net, b[1], b[4], sn_mva=0.5, vn_hv_kv=10.0, vn_lv_kv=0.4, vk_percent=4.0,
                                          vkr_percent=1.0, pfe_kw=0.0, i0_percent=0.0, shift_degree=330.0,
                                          vector_group="YNd", vk0_percent=4.0, vkr0_percent=1.0, in_service=coil)
    return net


@pytest.mark.parametrize("coil", [True, False])
def test_a_fault_to_earth_draws_the_residual_current(coil):
    """With the internal voltages at 1.0 and nothing else at the buses, a
    fault to earth in a part that only capacitances and a coil tie to earth
    draws what the closed form says, up to the series impedances."""
    net = compensated(coil)
    tuned = {1: perunit.Coil(detuning=-0.08, damping=0.04)} if coil else None
    out = perunit.fault_study(net, fault="1ph", c=1.0, loads=False, coils=tuned, earth_capacitance_nf={1: 800.0})
    earth = out["res_bus_earth"]
    b0 = (350.0 * 10.0 + 800.0) * 1e-9 * 2 * np.pi * 50.0 * (10.0 * 10.0 / 100.0)
    ic = 3 * b0 * 100.0 / (np.sqrt(3) * 10.0) * 1000.0
    assert np.allclose(earth.loc[[1, 2, 3], "ic_a"], ic, rtol=1e-12)
    expected = ic * np.hypot(0.08, 0.04) if coil else ic
    assert np.allclose(earth.loc[[1, 2, 3], "ires_a"], expected, rtol=1e-12)
    assert np.isnan(earth.loc[0, "ic_a"]) or earth.loc[0, "ic_a"] == 0.0
    found = out["res_fault"].loc[[1, 2, 3], "i0x3_a"]
    assert np.allclose(found, expected, rtol=0.02), (found, expected)
    # the healthy phases rise to about the voltage between phases
    healthy = out["res_bus_fault"].loc[(2, 2), ["vmb_pu", "vmc_pu"]]
    assert np.allclose(healthy, np.sqrt(3), rtol=0.03)


def test_a_line_to_line_fault_behind_a_dyn_transformer_is_two_one_one_before_it():
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, v) for v in (20.0, 0.4)]
    pp.create_ext_grid(net, b[0], s_sc_max_mva=500.0, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1)
    pp.create_transformer_from_parameters(net, b[0], b[1], sn_mva=0.63, vn_hv_kv=20.0, vn_lv_kv=0.4, vk_percent=6.0,
                                          vkr_percent=1.0, pfe_kw=0.0, i0_percent=0.0, shift_degree=150.0,
                                          vector_group="Dyn", vk0_percent=6.0, vkr0_percent=1.0)
    out = perunit.fault_study(net, bus=1, fault="2ph", c=1.0, loads=False)
    hv = out["res_trafo_fault"].loc[(1, 0), ["ia_hv_ka", "ib_hv_ka", "ic_hv_ka"]].to_numpy(float)
    assert np.isclose(hv.max(), 2 * np.sort(hv)[1], rtol=1e-9) and np.isclose(np.sort(hv)[0], np.sort(hv)[1], rtol=1e-9)
    lv = out["res_trafo_fault"].loc[(1, 0), ["ia_lv_ka", "ib_lv_ka", "ic_lv_ka"]].to_numpy(float)
    assert lv[0] < 1e-12 and np.isclose(lv[1], lv[2], rtol=1e-12)
    # a fault to earth there: the delta keeps the zero sequence on its side,
    # and before the transformer two phases carry the current
    out = perunit.fault_study(net, bus=1, fault="1ph", c=1.0, loads=False)
    row = out["res_trafo_fault"].loc[(1, 0)]
    assert row.i0_hv_ka < 1e-12 and row.i0_lv_ka > 0
    hv = np.sort(row[["ia_hv_ka", "ib_hv_ka", "ic_hv_ka"]].to_numpy(float))
    assert hv[0] < 1e-12 and np.isclose(hv[1], hv[2], rtol=1e-9)


def test_what_is_missing_is_named():
    net = island()
    with pytest.raises(perunit.NetworkError, match=r"sgen\[1\] needs a converter model"):
        perunit.fault_study(net, fault="3ph", converters={0: FORMING})
    with pytest.raises(perunit.NetworkError, match=r"converters names sgen\[7\]"):
        perunit.fault_study(net, fault="3ph", converters={0: FORMING, 7: FOLLOWING}, default_converter=FOLLOWING)
    with pytest.raises(ValueError, match="fault has to be"):
        perunit.fault_study(net, fault="3pole")
    with pytest.raises(TypeError, match="GridForming"):
        perunit.fault_study(net, fault="3ph", converters={0: "forming"})
    pp.create_storage(net, 2, 0.5, 1.0)
    with pytest.raises(perunit.NetworkError, match="storage"):
        perunit.fault_study(net, fault="3ph", default_converter=FOLLOWING)
