"""Three-winding transformers and series impedances in faults with earth.

Against what knows nothing of the code: the currents PowerFactory gives for
the network of IEC TR 60909-4; pandapower, for the vector groups it has a
model for; and for all of them the coils on the core (:mod:`windings`), held
against the tables together with Kirchhoff's current law at every bus.
``perunit.calc_fault`` is held against the same coils, with tap changers, in
``test_calc_fault.py``.
"""

import copy
import itertools
import warnings

import numpy as np
import pandapower as pp
import pytest
from random_sequence_networks import random_net_with_three_windings
from test_calc_sc_unbalanced import difference
from windings import Winding, group, line_currents, neutrals, star

import perunit

A = np.exp(2j * np.pi / 3)
ROOT3 = np.sqrt(3.0)
SIDES = ("hv", "mv", "lv")


def quiet(net, *args, **options):
    """calc_sc without its warnings, which other tests are about."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        perunit.calc_sc(net, *args, **options)


# ---------------------------------------------------------- other programs


def high_voltage_network(groups):
    """The meshed high-voltage network of IEC TR 60909-4 with its
    zero-sequence data, without its power station units. Network and expected
    values from pandapower's test suite: ``iec_60909_4_small`` and
    ``test_iec60909_example_4`` with its kin in
    ``pandapower/test/shortcircuit/test_1ph.py`` of the release 2.14.11 on
    PyPI, Copyright (c) 2016-2024 by University of Kassel and Fraunhofer
    Institute for Energy Economics and Energy System Technology (IEE), Kassel,
    used under the BSD 3-Clause License in ``LICENSE-pandapower.txt`` beside
    this file."""
    net = pp.create_empty_network(sn_mva=3)
    b1, b2, b3, b5 = (pp.create_bus(net, kv) for kv in (380.0, 110.0, 110.0, 110.0))
    b8 = pp.create_bus(net, 30.0)
    for b, ka, x0x, r0x0 in ((b1, 38, 3.0, 0.15), (b5, 16, 3.3, 0.2)):
        mva = ka * net.bus.vn_kv[b] * ROOT3
        pp.create_ext_grid(
            net, b, s_sc_max_mva=mva, rx_max=0.1, x0x_max=x0x, r0x0_max=r0x0, s_sc_min_mva=mva / 10, rx_min=0.1,
            x0x_min=x0x, r0x0_min=r0x0,
        )  # fmt: skip
    for vector_group in groups:
        pp.create_transformer3w_from_parameters(
            net, hv_bus=b1, mv_bus=b2, lv_bus=b8, vn_hv_kv=400.0, vn_mv_kv=120.0, vn_lv_kv=30.0, sn_hv_mva=350.0,
            sn_mv_mva=350.0, sn_lv_mva=50.0, pfe_kw=0, i0_percent=0, vk_hv_percent=21.0, vkr_hv_percent=0.26,
            vk_mv_percent=7.0, vkr_mv_percent=0.16, vk_lv_percent=10.0, vkr_lv_percent=0.16, vk0_hv_percent=44.1,
            vkr0_hv_percent=0.26, vk0_mv_percent=6.2996, vkr0_mv_percent=0.03714, vk0_lv_percent=6.2996,
            vkr0_lv_percent=0.03714, vector_group=vector_group, shift_mv_degree=0.0, shift_lv_degree=330.0,
        )  # fmt: skip
    for a, b, km, r, x, r0, x0 in (
        (b2, b3, 20, 0.12, 0.39, 0.32, 1.26), (b2, b5, 5, 0.12, 0.39, 0.52, 1.86),
        (b2, b5, 5, 0.12, 0.39, 0.52, 1.86), (b5, b3, 10, 0.096, 0.388, 0.22, 1.1),
    ):  # fmt: skip
        pp.create_line_from_parameters(
            net, a, b, km, r_ohm_per_km=r, x_ohm_per_km=x, c_nf_per_km=0, max_i_ka=1, r0_ohm_per_km=r0, x0_ohm_per_km=x0,
            c0_nf_per_km=0, g0_us_per_km=0, endtemp_degree=80,
        )  # fmt: skip
    return net


@pytest.mark.parametrize(
    ("groups", "case", "powerfactory"),
    [
        (("YNYd",), "max", [24.4009, 8.2481, 6.1728, 10.1851]),
        (("YYNd", "YNYd"), "max", [24.5772, 14.7247, 8.1060, 15.2749]),
        (("YNYNd", "YNYNd"), "max", [26.0499, 20.9472, 9.1722, 18.7457]),
        (("YNYNd", "YNYNd"), "min", [3.9622, 8.3914, 5.0248, 6.9413]),
    ],
)
def test_the_currents_powerfactory_gives(groups, case, powerfactory):
    net = high_voltage_network(groups)
    # The values for the lowest currents are those with K_T, as the edition of
    # 2001 is read; `kt_at_min` is there for them.
    quiet(net, [0, 1, 2, 3], fault="1ph", case=case, kt_at_min=True)
    assert net.res_bus_sc.ikss_ka.to_numpy() == pytest.approx(powerfactory, abs=1.1e-4)


@pytest.mark.parametrize("seeds", [range(0, 30), range(30, 60)], ids=str)
def test_random_networks_give_pandapowers_currents(seeds):
    without_a_side = 0
    for seed in seeds:
        net, options = random_net_with_three_windings(seed)
        size, where = difference(net, options)
        assert size < 1e-8, f"seed {seed} {list(net.trafo3w.vector_group)} {options}: {where} differs by {size:.2e}"
        without_a_side += (net.switch.et == "t3").any() or not net.bus.in_service.all()
    assert without_a_side >= 5


# --------------------------------------------------- the coils on the core

KV = (110.0, 35.0, 10.0)


def hours_that_fit(rng, letters):
    """By how many times 30 degrees the medium- and the low-voltage winding
    lag: even between two of a kind, odd between a star and a delta."""
    first = [int((letter == "d") != (letters[0] == "d")) for letter in letters[1:]]
    return [int(rng.choice(range(one, 12, 2))) for one in first]


def station(rng, letters):
    """A three-winding transformer with a feeder at the high-voltage side,
    at times another, and lines at some of its buses."""
    net = pp.create_empty_network(sn_mva=float(rng.choice([1.0, 100.0])))
    buses = [pp.create_bus(net, kv) for kv in KV]
    for k in sorted({0, *(int(k) for k in rng.choice(3, int(rng.integers(0, 2))))}):
        pp.create_ext_grid(
            net, buses[k], s_sc_max_mva=float(rng.uniform(300, 3000)), rx_max=0.1, x0x_max=float(rng.uniform(0.5, 3)),
            r0x0_max=0.2, s_sc_min_mva=float(rng.uniform(100, 300)), rx_min=0.2, x0x_min=1.0, r0x0_min=0.1,
        )  # fmt: skip
    hours = hours_that_fit(rng, letters)
    if rng.random() < 0.5:
        vector_group = letters[0].upper() + "".join(f"{letter}{hour}" for letter, hour in zip(letters[1:], hours))
    else:
        vector_group = letters[0].upper() + "".join(letters[1:])
    vk, vk0 = rng.uniform(6, 18, 3), rng.uniform(6, 18, 3)
    pp.create_transformer3w_from_parameters(
        net, *buses, vn_hv_kv=float(rng.choice([110.0, 121.0])), vn_mv_kv=float(rng.choice([35.0, 38.5])),
        vn_lv_kv=float(rng.choice([10.0, 10.5])), sn_hv_mva=float(rng.uniform(20, 90)),
        sn_mv_mva=float(rng.uniform(20, 90)), sn_lv_mva=float(rng.uniform(20, 90)), vk_hv_percent=vk[0],
        vk_mv_percent=vk[1], vk_lv_percent=vk[2], vkr_hv_percent=0.3, vkr_mv_percent=0.4, vkr_lv_percent=0.35,
        pfe_kw=0.0, i0_percent=0.0, shift_mv_degree=30.0 * hours[0], shift_lv_degree=30.0 * hours[1],
        vector_group=vector_group, vk0_hv_percent=vk0[0], vk0_mv_percent=vk0[1], vk0_lv_percent=vk0[2],
        vkr0_hv_percent=0.5, vkr0_mv_percent=0.6, vkr0_lv_percent=0.7,
    )  # fmt: skip
    for k, bus in enumerate(buses):
        if rng.random() < 0.7:
            pp.create_line_from_parameters(
                net, bus, pp.create_bus(net, KV[k]), float(rng.uniform(1, 9)), r_ohm_per_km=0.12, x_ohm_per_km=0.4,
                c_nf_per_km=0.0, max_i_ka=1.0, r0_ohm_per_km=0.3, x0_ohm_per_km=1.2,
                c0_nf_per_km=float(rng.choice([0.0, 200.0])), g0_us_per_km=0.0, endtemp_degree=80.0,
            )  # fmt: skip
    return net, hours


def phasor(row, name):
    return row[f"{name}_ka"] * np.exp(1j * np.radians(row[f"{name}_degree"]))


def lines_of(zero, positive, negative):
    """The quantities of the lines a, b, c of those of the sequences."""
    return np.array([zero + positive + negative, zero + positive * A**2 + negative * A, zero + positive * A + negative * A**2])


def furthest(net, letters, hours, bus, fault, case):
    """How far the tables of one fault are from the law of the coils and from
    Kirchhoff's current law, as a share of the current of the fault."""
    quiet(net, bus, fault=fault, case=case, branch_results=True)
    row, t = net.res_bus_sc.loc[bus], net.trafo3w.iloc[0]
    kv, v = net.bus.vn_kv, net.res_bus_v_sc
    if row.ikss_ka == 0.0:
        return 0.0
    # NaN: no zero-sequence voltage is defined there, and no winding asks for it
    volts = {
        b: [np.nan_to_num(v.at[b, f"vm_{s}_pu"] * np.exp(1j * np.radians(v.at[b, f"va_{s}_degree"]))) * kv[b] / ROOT3 for s in (0, 1, 2)]
        for b in net.bus.index
    }
    off = [0.0]
    into = {b: np.zeros(3, dtype=complex) for b in net.bus.index}

    pairs = [(t[f"vk_{s}_percent"], t[f"vkr_{s}_percent"]) for s in SIDES]
    factors = [0.95 * 1.1 / (1 + 0.6 * np.sqrt(vk**2 - vkr**2) / 100) if case == "max" else 1.0 for vk, vkr in pairs]
    sn = [t[f"sn_{s}_mva"] for s in SIDES]
    z1 = star(sn, *zip(*pairs), factors)
    z0 = star(sn, *([t[f"{name}_{s}_percent"] for s in SIDES] for name in ("vk0", "vkr0")), factors)
    ohm = neutrals(net, 0)
    coils = [Winding(letters[k], ([0] + hours)[k], t[f"vn_{s}_kv"], z1[k], z0[k], ohm[k]) for k, s in enumerate(SIDES)]
    at = [int(t[f"{s}_bus"]) for s in SIDES]
    result = net.res_trafo3w_sc.iloc[0]
    for b, side, expected in zip(at, SIDES, line_currents(coils, [lines_of(*volts[b]) for b in at])):
        current = np.array([phasor(result, f"ikss_{line}_{side}") for line in "abc"])
        into[b] += current
        off.append(np.abs(current - expected).max() * kv[b])
        off.append(abs(sum(current) - phasor(result, f"ikss_e_{side}")) * kv[b])
    for label, neutral in net.earthing.iterrows() if "earthing" in net else ():
        k, through = SIDES.index(neutral.side), net.res_earthing_sc.loc[label]
        if ohm[k] is None:  # an open disconnector
            assert through.isna().all()
            continue
        expected = phasor(result, f"ikss_e_{neutral.side}")
        off.append(abs(phasor(through, "ikss_e") - expected) * kv[at[k]])
        off.append(abs(through.vm_n_kv - abs(expected * ohm[k])) * row.ikss_ka)
    for label, line in net.line.iterrows():
        for side in ("from", "to"):
            into[int(line[f"{side}_bus"])] += [phasor(net.res_line_sc.loc[label], f"ikss_{p}_{side}") for p in "abc"]
    # before the fault no current flows and the faulted bus has the voltage factor
    rated = dict(zip(at, ((t[f"vn_{s}_kv"], hour) for s, hour in zip(SIDES, [0] + hours))))
    same_level = {b: next(a for a in at if kv[a] == kv[b]) for b in net.bus.index}
    c = 1.1 if case == "max" else 1.0
    for _, feeder in net.ext_grid.iterrows():
        b = int(feeder.bus)
        (to, to_hours), (of, of_hours) = rated[b], rated[same_level[bus]]
        before = c * kv[bus] / ROOT3 * to / of * np.exp(-1j * np.pi / 6 * (to_hours - of_hours))
        x = c * kv[b] ** 2 / feeder[f"s_sc_{case}_mva"] / np.sqrt(1 + feeder[f"rx_{case}"] ** 2)
        x0 = feeder[f"x0x_{case}"] * x
        z, zero = complex(feeder[f"rx_{case}"] * x, x), complex(feeder[f"r0x0_{case}"] * x0, x0)
        into[b] -= lines_of(-volts[b][0] / zero, (before - volts[b][1]) / z, -volts[b][2] / z)
    for b, current in into.items():
        if b == bus:
            lines = row[["ikss_a_ka", "ikss_b_ka", "ikss_c_ka"]].to_numpy(dtype=float)
            off.append(np.abs(np.abs(current) - lines).max() * kv[b])
            off.append(abs(abs(current.sum()) - row.ikss_e_ka) * kv[b])
        else:
            off.append(np.abs(current).max() * kv[b])
    return max(off) / (row.ikss_ka * kv[bus])


@pytest.mark.parametrize("letters", list(itertools.product(("y", "yn", "d"), repeat=3)), ids="".join)
def test_every_vector_group_against_the_coils_on_the_core(letters):
    rng = np.random.default_rng(sum(ord(c) * 7**k for k, c in enumerate("".join(letters))))
    ways = set()
    for with_neutrals in (False, True):
        net, hours = station(rng, letters)
        for side, letter in zip(SIDES, letters):
            if with_neutrals and letter == "yn":  # a resistor, a coil, a disconnector that may be open
                perunit.create_earthing(
                    net, 0, "trafo3w", side=side, rn_ohm=float(rng.uniform(0, 30)), xn_ohm=float(rng.choice([0, 5, 50])),
                    closed=bool(rng.random() < 0.7),
                )  # fmt: skip
        for bus, fault in itertools.product(net.bus.index, ("1ph", "2ph", "2ph-g")):
            case = str(rng.choice(["max", "min"]))
            off = furthest(net, letters, hours, bus, fault, case)
            assert off < 1e-7, (net.trafo3w.vector_group[0], hours, fault, bus, case)
            ways.add(net.res_bus_sc.zero_path[bus] if fault != "2ph" else None)
    assert 2.0 in ways  # at the feeder at least


# ------------------------------------------------------------------ by hand


def substation(vector_group="YNynd", **trafo3w):
    """110/35/10 kV, 63 MVA, behind a feeder of 2000 MVA."""
    net = pp.create_empty_network(sn_mva=100.0)
    buses = [pp.create_bus(net, kv) for kv in KV]
    pp.create_ext_grid(
        net, buses[0], s_sc_max_mva=2000.0, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1, s_sc_min_mva=1000.0, rx_min=0.1,
        x0x_min=1.0, r0x0_min=0.1,
    )  # fmt: skip
    data = dict(
        vn_hv_kv=110.0, vn_mv_kv=35.0, vn_lv_kv=10.0, sn_hv_mva=63.0, sn_mv_mva=63.0, sn_lv_mva=63.0, vk_hv_percent=10.5,
        vk_mv_percent=6.5, vk_lv_percent=17.5, vkr_hv_percent=0.0, vkr_mv_percent=0.0, vkr_lv_percent=0.0, pfe_kw=0.0,
        i0_percent=0.0, shift_mv_degree=0.0, shift_lv_degree=330.0, vk0_hv_percent=9.0, vk0_mv_percent=6.0,
        vk0_lv_percent=16.0, vkr0_hv_percent=0.0, vkr0_mv_percent=0.0, vkr0_lv_percent=0.0,
    )  # fmt: skip
    data.update(trafo3w)
    pp.create_transformer3w_from_parameters(net, *buses, vector_group=vector_group, **data)
    return net


def test_the_zero_sequence_impedances_of_a_substation_by_hand():
    net = substation()
    quiet(net, fault="1ph", case="min")
    at = net.res_bus_sc
    # the star of 9, 6 and 16 %: 9.5, -0.5 and 6.5 % of 110 kV^2 / 63 MVA
    base = np.array(KV) ** 2 / 63.0
    hv, mv, lv = 0.095, -0.005, 0.065
    feeder = complex(0.1, 1.0) / np.sqrt(1.01) * KV[0] ** 2 / 1000.0
    x0, r0 = feeder.imag, 0.1 * feeder.imag
    behind = complex(r0, x0) / base[0]
    assert complex(at.rk0_ohm[1], at.xk0_ohm[1]) == pytest.approx(
        base[1] * (1j * mv + 1 / (1 / (1j * lv) + 1 / (1j * hv + behind))), rel=1e-12
    )
    assert complex(at.rk0_ohm[0], at.xk0_ohm[0]) == pytest.approx(
        base[0] / (1 / behind + 1 / (1j * (hv + lv))), rel=1e-12
    )
    # behind the delta there is no way back
    assert at.zero_path.tolist() == [2, 2, 0] and at.ikss_ka[2] == 0.0
    # K_T of every pair of windings, for the highest currents
    quiet(net, 1, fault="1ph", case="max")
    k = [0.95 * 1.1 / (1 + 0.6 * x) for x in (0.105, 0.065, 0.175)]
    hm, ml, hl = 0.09 * k[0], 0.06 * k[1], 0.16 * k[2]
    hv, mv, lv = (hm + hl - ml) / 2, (hm + ml - hl) / 2, (ml + hl - hm) / 2
    behind = complex(0.1, 1.0) / np.sqrt(1.01) * 1.1 * KV[0] ** 2 / 2000.0 / base[0]
    behind = complex(0.1 * behind.imag, behind.imag)
    expected = base[1] * (1j * mv + 1 / (1 / (1j * lv) + 1 / (1j * hv + behind)))
    assert complex(net.res_bus_sc.rk0_ohm[1], net.res_bus_sc.xk0_ohm[1]) == pytest.approx(expected, rel=1e-12)


# rated powers in MVA and short-circuit voltages of the pairs (high to medium,
# medium to low, high to low voltage), of which one is the sum of the others
IN_A_ROW = [
    ((50.0, 50.0, 50.0), (10.5, 6.5, 17.0)),
    ((50.0, 50.0, 50.0), (17.0, 6.5, 10.5)),
    ((50.0, 50.0, 50.0), (14.0, 23.0, 9.0)),
    ((180.0, 180.0, 90.0), (14.0, 4.5, 11.5)),
    ((1000.0, 1000.0, 300.0), (14.0, 10.2, 14.4)),
    ((63.0, 63.0, 31.5), (10.4, 3.3, 8.5)),
]


def three_in_a_row(sn, vk, sn_mva=100.0, vkr=(0.0, 0.0, 0.0), group="YNynd"):
    net = pp.create_empty_network(sn_mva=sn_mva)
    buses = [pp.create_bus(net, kv) for kv in KV]
    pp.create_ext_grid(
        net, buses[0], s_sc_max_mva=3000.0, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1, s_sc_min_mva=2000.0, rx_min=0.1,
        x0x_min=1.0, r0x0_min=0.1,
    )  # fmt: skip
    data = {f"{of}_{side}_percent": value for of, values in (("vk", vk), ("vk0", vk), ("vkr", vkr), ("vkr0", vkr)) for side, value in zip(SIDES, values)}
    pp.create_transformer3w_from_parameters(
        net, *buses, *KV, *sn, pfe_kw=0.0, i0_percent=0.0, shift_mv_degree=0.0, shift_lv_degree=330.0, vector_group=group, **data,
    )  # fmt: skip
    return net


@pytest.mark.parametrize(("sn", "vk"), IN_A_ROW)
def test_one_branch_of_the_star_may_have_no_impedance(sn, vk):
    """One winding of many transformers lies between the two others, so that
    the short-circuit voltages of its pairs add up to the third. With 10.5,
    6.5 and 17 % its branch of the star is exactly zero, and what other values
    leave of it is rounding."""
    # what stands for nothing is a millionth of the impedances of 1000 MVA, less for less
    small = 3e-7 * max(1.0, sn[0] / 100.0)
    net = three_in_a_row(sn, vk)
    feeder = complex(0.1, 1.0) / np.sqrt(1.01) * KV[0] ** 2 / 2000.0
    quiet(net, case="min")
    behind = [feeder] + [
        feeder + 1j * vk[k] / 100.0 * KV[0] ** 2 / min(sn[0], sn[other]) for k, other in ((0, 1), (2, 2))
    ]
    expected = [KV[0] ** 2 / ROOT3 / kv / abs(z) for z, kv in zip(behind, KV)]
    assert net.res_bus_sc.ikss_ka.to_numpy() == pytest.approx(expected, rel=small)
    for case, bus, fault in itertools.product(("min", "max"), range(3), ("1ph", "2ph", "2ph-g")):
        assert furthest(net, ("yn", "yn", "d"), [0, 11], bus, fault, case) < small, (case, bus, fault)
    # the same from two transformers that meet at the bus of that winding
    between = {(a, b): value / min(sn[a], sn[b]) for (a, b), value in zip(((0, 1), (1, 2), (0, 2)), vk)}
    k = {(1, 2): 0, (0, 2): 1, (0, 1): 2}[max(between, key=between.get)]
    for sn_mva in (1.0, 100.0):
        net = three_in_a_row(sn, vk, sn_mva)
        two = copy.deepcopy(net)
        two.trafo3w["in_service"] = False
        turn = {(0, 1): 0.0, (1, 2): 330.0, (0, 2): 330.0}
        for pair, value in zip(((0, 1), (1, 2), (0, 2)), vk):
            if k in pair:
                a, b = pair
                pp.create_transformer_from_parameters(two, a, b, min(sn[a], sn[b]), KV[a], KV[b], 0.0, value, 0.0, 0.0, shift_degree=turn[pair])
        for n in (net, two):
            pp.create_load(n, 1, 0.5 * sn[1], 0.1 * sn[1])
            pp.create_load(n, 2, 0.3 * sn[2], -0.1 * sn[2])
        for algorithm in ("nr", "fdbx"):
            for n in (net, two):
                perunit.runpp(n, algorithm=algorithm)
            assert net.res_bus.vm_pu.to_numpy() == pytest.approx(two.res_bus.vm_pu.to_numpy(), abs=small)
            assert net.res_bus.va_degree.to_numpy() == pytest.approx(two.res_bus.va_degree.to_numpy(), abs=60 * small)
        for n in (net, two):
            perunit.rundcpp(n)
        assert net.res_bus.va_degree.to_numpy() == pytest.approx(two.res_bus.va_degree.to_numpy(), abs=60 * small)
        for n in (net, two):
            perunit.calc_fault(n, 2, fault="2ph")
        assert net.res_bus_fault.ikss_ka[2] == pytest.approx(two.res_bus_fault.ikss_ka[2], rel=small)


def test_two_windings_without_an_impedance_between_them_are_refused():
    # two branches of the star are zero, exactly or but for rounding
    for sn, vk in (((50.0,) * 3, (0.0, 6.5, 6.5)), ((180.0, 180.0, 90.0), (0.0, 4.6, 4.6)), ((63.0, 40.0, 31.5), (0.0, 4.7, 4.7))):
        net = three_in_a_row(sn, vk)
        for solve in (perunit.runpp, perunit.calc_sc):
            with pytest.raises(perunit.NetworkError, match=r"trafo3w\[0\] has no series impedance"):
                solve(net)


@pytest.mark.parametrize("group", ["YNyd", "YNdy", "YNyny", "YNyyn", "Yynd", "Yynyn", "Ydyn", "Dyny", "Dyyn", "YNynd"])
def test_only_what_can_be_measured_is_asked_for(group):
    """Of two windings that carry zero-sequence current there is one
    zero-sequence test, and no result depends on values for the others."""
    letters = [letter for letter in ("yn", "y", "d")]
    windings, rest = [], group.lower()
    while rest:
        letter = next(one for one in letters if rest.startswith(one))
        windings.append(letter)
        rest = rest[len(letter) :]
    carries = [w != "y" for w in windings]
    odd = [(w == "d") != (windings[0] == "d") for w in windings]
    for vkr0 in (0.0, 0.4):
        net = three_in_a_row((63.0, 40.0, 31.5), (11.0, 5.0, 9.0), group=group)
        net.trafo3w["shift_mv_degree"], net.trafo3w["shift_lv_degree"] = (30.0 * one for one in odd[1:])
        pp.create_ext_grid(net, 1, s_sc_max_mva=400.0, rx_max=0.1, x0x_max=2.0, r0x0_max=0.1)
        for side in SIDES:
            net.trafo3w[f"vkr0_{side}_percent"] = vkr0
        given = {}
        for bus, fault in itertools.product(range(3), ("1ph", "2ph-g")):
            quiet(net, bus, fault=fault, branch_results=True)
            given[bus, fault] = {name: net[name].copy() for name in ("res_bus_sc", "res_trafo3w_sc", "res_bus_v_sc")}
        for side, (a, b) in zip(SIDES, ((0, 1), (1, 2), (0, 2))):
            if not (carries[a] and carries[b]):
                net.trafo3w[[f"vk0_{side}_percent", f"vkr0_{side}_percent"]] = np.nan
        for (bus, fault), tables in given.items():
            quiet(net, bus, fault=fault, branch_results=True)
            for name, table in tables.items():
                assert np.allclose(net[name], table, rtol=1e-9, atol=1e-9, equal_nan=True), (bus, fault, name)
        # the pair that does carry is needed
        for side, (a, b) in zip(SIDES, ((0, 1), (1, 2), (0, 2))):
            if carries[a] and carries[b]:
                without = copy.deepcopy(net)
                without.trafo3w[f"vk0_{side}_percent"] = np.nan
                with pytest.raises(perunit.NetworkError, match=f"vk0_{side}_percent"):
                    quiet(without, windings.index("yn"), fault="1ph")


@pytest.mark.parametrize("low_kv", [10.0, 0.4])
@pytest.mark.parametrize("why", ["the bus is out of service", "the switch is open"])
def test_a_delta_that_supplies_nothing_carries_zero_sequence_current_all_the_same(why, low_kv):
    net = substation(vn_lv_kv=low_kv)
    net.bus.loc[2, "vn_kv"] = low_kv
    at_low_voltage = dict(lv_tol_percent=6)  # c_max is 1.05 there, in K_T too
    quiet(net, [0, 1], fault="1ph", **at_low_voltage)
    expected = net.res_bus_sc.copy()
    if why == "the switch is open":
        pp.create_switch(net, 2, 0, "t3", closed=False)
    else:
        net.bus.loc[2, "in_service"] = False
    quiet(net, [0, 1], fault="1ph", **at_low_voltage)
    assert np.allclose(net.res_bus_sc.to_numpy(), expected.to_numpy(), rtol=1e-12, atol=0.0)
    # an earthed star with no other way takes nothing, whatever its data are
    net.trafo3w["vector_group"] = "Yynd"
    for column in ("vk0_hv_percent", "vk0_mv_percent", "vk0_lv_percent"):
        net.trafo3w[column] = np.nan
    quiet(net, 0, fault="1ph")
    with pytest.raises(perunit.NetworkError, match=r"trafo3w\[0\].*vk0_mv_percent"):
        perunit.calc_sc(net, 1, fault="1ph")


def test_the_core_of_a_transformer_without_a_delta_is_left_out_with_a_warning():
    # both neutrals earthed: a way through, and no way to earth in the transformer itself
    net = substation("YNyny", shift_lv_degree=0.0)
    with pytest.warns(UserWarning, match=r"trafo3w\[0\].*without a delta winding.*core.*too low"):
        perunit.calc_sc(net, 1, fault="1ph", case="min")
    at = net.res_bus_sc.loc[1]
    x = 1000.0 * np.sqrt(1.01)  # of the feeder, in MVA
    assert at.xk0_ohm == pytest.approx(KV[1] ** 2 * (0.09 / 63.0 + 1.0 / x), rel=1e-12) and at.zero_path == 2
    with pytest.warns(UserWarning, match=r"trafo3w\[0\].*without a delta winding.*core.*too low"):
        perunit.calc_fault(net, 1, fault="1ph", case="min")
    # one earthed neutral, and nothing else that would carry the ampere-turns: no way at all
    net = substation("YNyy", shift_lv_degree=0.0)
    with pytest.warns(UserWarning, match="without a delta winding"):
        perunit.calc_sc(net, [0, 1], fault="1ph")
    alone = copy.deepcopy(net)
    alone.trafo3w["in_service"] = False
    quiet(alone, 0, fault="1ph")
    assert net.res_bus_sc.ikss_ka[0] == pytest.approx(alone.res_bus_sc.ikss_ka[0], rel=1e-12)
    assert net.res_bus_sc.ikss_ka[1] == 0.0
    # nothing to say of a fault that does not reach it, and of one without earth
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        for solve in (perunit.calc_sc, perunit.calc_fault):
            solve(net, 1, fault="1ph")
            solve(net, fault="2ph")
            solve(substation(), fault="1ph")


def test_stars_wound_against_each_other_turn_the_zero_sequence():
    # YNyn6: the zero-sequence voltage and current of the medium-voltage side the other way round
    tables = {}
    for shift in (0.0, 180.0):
        net = substation(f"YNyn{int(shift / 30)}d11", shift_mv_degree=shift)
        quiet(net, 0, fault="1ph", case="min", branch_results=True)
        tables[shift] = net
        pp.create_line_from_parameters(
            net, 1, pp.create_bus(net, 35.0), 10.0, r_ohm_per_km=0.1, x_ohm_per_km=0.4, c_nf_per_km=0.0, max_i_ka=1.0,
            r0_ohm_per_km=0.3, x0_ohm_per_km=1.2, c0_nf_per_km=300.0, endtemp_degree=80.0,
        )  # fmt: skip
        quiet(net, 0, fault="1ph", case="min", branch_results=True)
    one, other = (tables[shift].res_bus_v_sc.loc[1] for shift in (0.0, 180.0))
    assert one.vm_0_pu == pytest.approx(other.vm_0_pu, rel=1e-9) and one.vm_0_pu > 0.05
    assert abs((one.va_0_degree - other.va_0_degree) % 360.0) == pytest.approx(180.0)
    # the line voltages are those of a system turned by 180 degrees: the same magnitudes
    for line in "abc":
        assert one[f"vm_{line}_pu"] == pytest.approx(other[f"vm_{line}_pu"], rel=1e-9)
    a, b = (tables[shift].res_bus_sc.ikss_ka[0] for shift in (0.0, 180.0))
    assert a == pytest.approx(b, rel=1e-12)


def test_a_transformer_with_two_low_voltage_windings_by_hand():
    # 10/0.4/0.4 kV in Dyn11yn11 as in a data centre, fault to earth at one of the low-voltage buses.
    # K_T takes the voltage factor of the lower voltage of a pair of windings, here 1.05 for all three.
    net = pp.create_empty_network(sn_mva=1.0)
    hv, a, b = (pp.create_bus(net, kv) for kv in (10.0, 0.4, 0.4))
    pp.create_ext_grid(net, hv, s_sc_max_mva=300.0, rx_max=0.0, x0x_max=1.0, r0x0_max=0.0)
    pp.create_transformer3w_from_parameters(
        net, hv, a, b, vn_hv_kv=10.0, vn_mv_kv=0.4, vn_lv_kv=0.4, sn_hv_mva=2.5, sn_mv_mva=1.25, sn_lv_mva=1.25,
        vk_hv_percent=6.0, vk_mv_percent=11.0, vk_lv_percent=6.0, vkr_hv_percent=0.0, vkr_mv_percent=0.0,
        vkr_lv_percent=0.0, pfe_kw=0.0, i0_percent=0.0, shift_mv_degree=330.0, shift_lv_degree=330.0, vector_group="Dynyn",
        vk0_hv_percent=5.5, vk0_mv_percent=10.0, vk0_lv_percent=5.5, vkr0_hv_percent=0.0, vkr0_mv_percent=0.0, vkr0_lv_percent=0.0,
    )  # fmt: skip
    # on 1.25 MVA and 0.4 kV: each pair with its own factor, then the star
    base = 0.4**2 / 1.25
    k_t = {vk: 0.95 * 1.05 / (1 + 0.6 * vk) for vk in (0.06, 0.11)}

    def star_of(hv_mv, mv_lv, lv_hv):
        pairs = hv_mv * k_t[0.06], mv_lv * k_t[0.11], lv_hv * k_t[0.06]
        half = sum(pairs) / 2
        return half - pairs[1], half - pairs[2], half - pairs[0]

    (h1, a1, _), (h0, a0, _) = star_of(0.06, 0.11, 0.06), star_of(0.055, 0.10, 0.055)
    x1 = base * (1.1 * 1.25 / 300.0 + h1 + a1)
    x0 = base * (h0 + a0)  # the delta is closed in itself; the other star carries nothing
    quiet(net, a, fault="1ph", lv_tol_percent=6)
    current = 1.05 * ROOT3 * 0.4 / (2 * x1 + x0)
    assert net.res_bus_sc.ikss_ka[a] == pytest.approx(current, rel=1e-12) and 28 < current < 33


def test_a_resistor_at_the_neutral_of_the_medium_voltage_side_by_hand():
    # 110/35/10 kV in YNynd11 with 20 ohm at the 35 kV neutral, fault at 35 kV
    net = substation()
    row = perunit.create_earthing(net, 0, "trafo3w", side="mv", rn_ohm=20.0)
    quiet(net, 1, fault="1ph", case="min", branch_results=True)
    base = KV[1] ** 2 / 63.0
    x = np.sqrt(1.01)
    feeder = complex(0.1, 1.0) / x * KV[0] ** 2 / 1000.0 / (KV[0] ** 2 / 63.0)
    z1 = base * (feeder + 0.105j)
    behind = complex(0.1 * feeder.imag, feeder.imag)
    z0 = base * (-0.005j + 1 / (1 / 0.065j + 1 / (0.095j + behind))) + 3 * 20.0
    current = 3 * KV[1] / ROOT3 / abs(2 * z1 + z0)
    assert net.res_bus_sc.ikss_ka[1] == pytest.approx(current, rel=1e-12) and 0.9 < current < 1.0
    # all of it flows through the resistor, whose voltage is that of the neutral
    through = net.res_earthing_sc.loc[row]
    assert through.ikss_e_ka == pytest.approx(current, rel=1e-12)
    assert through.vm_n_kv == pytest.approx(20.0 * current, rel=1e-12)
    # with the disconnector open nothing returns; the transformer has no other way at 35 kV
    net.earthing.loc[row, "closed"] = False
    quiet(net, 1, fault="1ph", case="min", branch_results=True)
    assert net.res_bus_sc.ikss_ka[1] == 0.0 and net.res_bus_sc.zero_path[1] == 0
    assert net.res_earthing_sc.isna().all(axis=None)
    # without the row the neutral is earthed directly, as the vector group has it
    direct = substation()
    quiet(direct, 1, fault="1ph", case="min")
    net.earthing.loc[row, ["closed", "rn_ohm"]] = [True, 0.0]
    quiet(net, 1, fault="1ph", case="min")
    assert net.res_bus_sc.ikss_ka[1] == pytest.approx(direct.res_bus_sc.ikss_ka[1], rel=1e-12)


def test_an_earth_fault_at_high_voltage_moves_the_neutral_of_a_medium_voltage_network():
    # The 35 kV network has 200 km of lines and an arc suppression coil at the neutral of the transformer.
    # A fault at 110 kV moves that neutral if the 110 kV neutral of the transformer is earthed, and not if it
    # is isolated (but for the capacitance between the windings, which no table holds).
    def neutral(closed):
        net = substation()
        pp.create_line_from_parameters(
            net, 1, pp.create_bus(net, 35.0), 200.0, r_ohm_per_km=0.1, x_ohm_per_km=0.4, c_nf_per_km=9.0, max_i_ka=1.0,
            r0_ohm_per_km=0.3, x0_ohm_per_km=1.2, c0_nf_per_km=5.0, g0_us_per_km=0.0, endtemp_degree=80.0,
        )  # fmt: skip
        perunit.create_earthing(net, 0, "trafo3w", side="hv", closed=closed)
        coil = perunit.create_earthing(net, 0, "trafo3w", side="mv", rn_ohm=30.0, xn_ohm=1200.0)
        quiet(net, 0, fault="1ph", branch_results=True)
        return net.res_earthing_sc.vm_n_kv[coil], net.res_bus_v_sc.vm_0_pu[1] * 35.0 / ROOT3

    (isolated, _), (earthed, at_the_bus) = neutral(False), neutral(True)
    assert isolated < 1e-9 < 0.5 < earthed
    # the coil is near resonance with the capacitance: its voltage is above what the bus shows
    assert earthed > 0.9 * at_the_bus


def test_a_row_for_a_neutral_that_cannot_be_is_refused():
    for changes, message in (
        ({"side": "lv", "vn_kv": 10.0}, "side names a winding that has no neutral"),
        ({"side": None}, 'side has to be "hv", "mv" or "lv"'),
        ({"element": 7}, "element names a three-winding transformer that does not exist"),
        ({"x0_ohm": 1.0}, "x0_ohm has to be zero"),
        ({"rn_ohm": -1.0}, "rn_ohm has to be zero or positive"),
        ({"xn_ohm": np.nan}, "xn_ohm"),
        ({"vn_kv": 110.0}, "vn_kv is not the nominal voltage of its bus"),
        ({"vn_kv": 36.0}, "vn_kv is not the nominal voltage of its bus"),
        ({"element_type": "bus", "element": 1}, "side is for a neutral of a three-winding transformer only"),
    ):
        net = substation()
        perunit.create_earthing(net, 0, "trafo3w", side="mv", rn_ohm=20.0)
        for column, value in changes.items():
            net.earthing[column] = value
        with pytest.raises(perunit.NetworkError, match=rf"earthing\[0\]\.{message}"):
            perunit.calc_sc(net, 1, fault="1ph")
        perunit.calc_sc(net, 1, fault="3ph")
    # the impedances of the windings are in net.trafo3w, and nothing is missing without the columns
    net = substation()
    perunit.create_earthing(net, 0, "trafo3w", side="mv", rn_ohm=20.0)
    quiet(net, 1, fault="1ph")
    ka = net.res_bus_sc.ikss_ka[1]
    net["earthing"] = net.earthing.drop(columns=["r0_ohm", "x0_ohm"])
    quiet(net, 1, fault="1ph")
    assert net.res_bus_sc.ikss_ka[1] == ka
    # two rows in effect for one neutral; with one of them open the other counts
    net = substation()
    for ohm in (20.0, 30.0):
        perunit.create_earthing(net, 0, "trafo3w", side="mv", rn_ohm=ohm)
    with pytest.raises(perunit.NetworkError, match=r"earthing\[1\].*another row in effect"):
        perunit.calc_sc(net, 1, fault="1ph")
    net.earthing.loc[0, "closed"] = False
    quiet(net, 1, fault="1ph")
    one = substation()
    perunit.create_earthing(one, 0, "trafo3w", side="mv", rn_ohm=30.0)
    quiet(one, 1, fault="1ph")
    assert net.res_bus_sc.equals(one.res_bus_sc)
    for arguments, message in (
        (dict(), "side has to be"), (dict(side="mv", x0_ohm=1.0), "in net.trafo3w"), (dict(side="iv"), "side has to be"),
    ):  # fmt: skip
        with pytest.raises(ValueError, match=message):
            perunit.create_earthing(net, 0, "trafo3w", **arguments)
    with pytest.raises(ValueError, match="three-winding transformer only"):
        perunit.create_earthing(net, 0, side="hv", x0_ohm=1.0)


def test_what_cannot_be_calculated_is_refused_by_name():
    for changes, message in (
        ({"vector_group": "YNznd"}, "zigzag"),
        ({"vector_group": None}, "vector_group"),
        ({"vector_group": "YNd"}, "three windings"),
        ({"vk0_mv_percent": np.nan}, "vk0_mv_percent"),
        ({"vkr0_lv_percent": np.nan}, "vkr0_lv_percent"),
        ({"vk0_hv_percent": 0.0}, "vk0_hv_percent.*positive"),
        ({"vkr0_hv_percent": 12.0}, "vkr0_hv_percent.*between zero"),
    ):
        net = substation()
        for column, value in changes.items():
            net.trafo3w[column] = value
        with pytest.raises(perunit.NetworkError, match=rf"trafo3w\[0\].*{message}"):
            perunit.calc_sc(net, 1, fault="1ph", case="min")
        perunit.calc_sc(net, 1, fault="3ph")


# ------------------------------------------------------- series impedances


def test_a_reactor_in_the_zero_sequence_by_hand():
    net = pp.create_empty_network(sn_mva=10.0)
    a, b = pp.create_bus(net, 10.0), pp.create_bus(net, 10.0)
    pp.create_ext_grid(net, a, s_sc_min_mva=200.0, rx_min=0.0, x0x_min=1.0, r0x0_min=0.0, s_sc_max_mva=200.0, rx_max=0.0)
    pp.create_impedance(net, a, b, sn_mva=20.0, rft_pu=0.0, xft_pu=0.06, rft0_pu=0.01, xft0_pu=0.03)
    quiet(net, b, fault="1ph", case="min", branch_results=True)
    # 100 / 200 ohm of the feeder, 100 / 20 ohm times the values of the reactor
    z1, z0 = 0.5j + 0.3j, 0.5j + 0.05 + 0.15j
    at = net.res_bus_sc.loc[b]
    assert complex(at.rk0_ohm, at.xk0_ohm) == pytest.approx(z0, rel=1e-12)
    assert at.ikss_ka == pytest.approx(3 * 10.0 / ROOT3 / abs(2 * z1 + z0), rel=1e-12)
    # what is missing is named; what is asked for nowhere else is not
    net.impedance["xft0_pu"] = np.nan
    with pytest.raises(perunit.NetworkError, match=r"impedance\[0\].*xft0_pu"):
        perunit.calc_sc(net, b, fault="1ph")
    quiet(net, b, fault="2ph")
