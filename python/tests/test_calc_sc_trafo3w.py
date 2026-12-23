"""perunit.calc_sc for unbalanced faults in networks with three-winding
transformers and impedance elements.

Against pandapower where pandapower has the vector group. Where it has
not (ten of the 27 triples of earthed star, star and delta; an impedance
or a disconnector at a neutral; two lines and earth): against a nodal
calculation in ohm that is written out here, against the two-winding
transformer that is the same circuit, and against the formulas of
symmetrical components.

Thermal currents are compared with pandapower's put right where perunit
differs from them on purpose (thermal_current.py; docs/reports/M2S.md,
differences 4, 14 and 15): at a frequency other than 50 Hz, above a factor
of the peak current of 1.99, and under method B for meshed networks.
perunit's own values there are pinned in test_thermal_current.py.
"""

import copy
import logging
import warnings

import numpy as np
import pandapower as pp
import pandapower.shortcircuit as sc
import pandas as pd
import pytest

import perunit
from thermal_current import put_right

logging.getLogger("pandapower").setLevel(logging.ERROR)

# The vector groups pandapower 3.5.6 models for three windings, and the
# eight of star and delta alone, which it leaves open.
MODELLED = ["YNyd", "YNdy", "Yynd", "Ydyn", "YNynd", "YNdyn", "YNdd", "YNyy", "Dynyn"]
OPEN = [h + m + l for h in "YD" for m in "yd" for l in "yd"]
# Every triple of earthed star, star and delta.
ALL = [h + m + l for h in ("YN", "Y", "D") for m in ("yn", "y", "d") for l in ("yn", "y", "d")]

# A transformer of 63/40/25 MVA rated 115/21/10.5 kV, for buses of 110, 20
# and 10 kV. The short-circuit voltages are those of the pairs high-medium
# (`hv`), medium-low (`mv`) and high-low (`lv`), as pandapower names them.
TRANSFORMER = dict(
    vn_hv_kv=115.0, vn_mv_kv=21.0, vn_lv_kv=10.5, sn_hv_mva=63.0, sn_mv_mva=40.0, sn_lv_mva=25.0,
    vk_hv_percent=10.5, vk_mv_percent=6.5, vk_lv_percent=17.0, vkr_hv_percent=0.4, vkr_mv_percent=0.35,
    vkr_lv_percent=0.5, pfe_kw=0.0, i0_percent=0.0, vk0_hv_percent=9.0, vk0_mv_percent=6.0, vk0_lv_percent=15.0,
    vkr0_hv_percent=0.5, vkr0_mv_percent=0.3, vkr0_lv_percent=0.6,
)  # fmt: skip
FEEDERS = [
    dict(s_sc_max_mva=5000.0, rx_max=0.1, s_sc_min_mva=3000.0, rx_min=0.15, x0x_max=2.0, r0x0_max=0.2, x0x_min=3.0, r0x0_min=0.3),
    dict(s_sc_max_mva=500.0, rx_max=0.2, s_sc_min_mva=300.0, rx_min=0.25, x0x_max=1.5, r0x0_max=0.3, x0x_min=2.5, r0x0_min=0.35),
    dict(s_sc_max_mva=200.0, rx_max=0.3, s_sc_min_mva=100.0, rx_min=0.35, x0x_max=1.2, r0x0_max=0.4, x0x_min=2.2, r0x0_min=0.45),
]  # fmt: skip
SIDES = ("hv", "mv", "lv")


def windings(group):
    """The letters of the three windings of a vector group, in lower case,
    without its clock numbers."""
    rest, found = group.lower(), []
    while rest:
        letters = next(name for name in ("yn", "y", "d") if rest.startswith(name))
        found.append(letters)
        rest = rest[len(letters) :].lstrip("0123456789")
    return found


def shifts(group):
    """Phase shifts that fit a vector group: a star against a delta turns
    by 150 degrees here, two alike by none."""
    high, medium, low = windings(group)
    return [0.0 if (high == "d") == (other == "d") else 150.0 for other in (medium, low)]


def add_transformer(net, buses, group, **changes):
    shift_mv, shift_lv = shifts(group)
    data = dict(TRANSFORMER, shift_mv_degree=shift_mv, shift_lv_degree=shift_lv, vector_group=group)
    data.update(changes)
    return pp.create_transformer3w_from_parameters(net, *buses, **data)


def station(group, **changes):
    """110, 20 and 10 kV, each with a feeder at the end of a line, and the
    transformer between the three."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 110.0, 20.0, 20.0, 10.0, 10.0)]
    for bus, feeder in zip((b[0], b[3], b[5]), FEEDERS):
        pp.create_ext_grid(net, bus, **feeder)
    lines = [
        (0, 1, 12.0, dict(r_ohm_per_km=0.06, x_ohm_per_km=0.4, c_nf_per_km=9.0, r0_ohm_per_km=0.25, x0_ohm_per_km=1.2, c0_nf_per_km=5.0)),
        (2, 3, 4.0, dict(r_ohm_per_km=0.12, x_ohm_per_km=0.35, c_nf_per_km=250.0, r0_ohm_per_km=0.5, x0_ohm_per_km=1.3, c0_nf_per_km=140.0)),
        (4, 5, 2.0, dict(r_ohm_per_km=0.2, x_ohm_per_km=0.3, c_nf_per_km=300.0, r0_ohm_per_km=0.7, x0_ohm_per_km=1.1, c0_nf_per_km=300.0)),
    ]  # fmt: skip
    for start, end, km, data in lines:
        pp.create_line_from_parameters(net, b[start], b[end], km, max_i_ka=1.0, endtemp_degree=80.0, **data)
    add_transformer(net, (b[1], b[2], b[4]), group, **changes)
    return net


def terminals(group, fed=(0, 1, 2), levels=(110.0, 20.0, 10.0), **changes):
    """The transformer alone between buses of 110, 20 and 10 kV, or of
    `levels`, with a feeder at each of the terminals `fed`."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, vn_kv) for vn_kv in levels]
    for k in fed:
        pp.create_ext_grid(net, b[k], **FEEDERS[k])
    add_transformer(net, b, group, **changes)
    return net


def neutral(net, side, rn_ohm=0.0, xn_ohm=0.0, closed=True, index=None):
    """A row of perunit's own table for the neutral of the winding `side`
    of the three-winding transformer."""
    rows = net["earthing"] if "earthing" in net else None
    if index is None:
        index = 0 if rows is None else int(rows.index.max()) + 1
    row = pd.DataFrame(
        {
            "element_type": ["trafo3w"], "element": [int(net.trafo3w.index[0])], "side": [side], "rn_ohm": [rn_ohm],
            "xn_ohm": [xn_ohm], "closed": [closed], "in_service": [True],
        },
        index=[index],
    )  # fmt: skip
    net["earthing"] = row if rows is None else pd.concat([rows, row])


def pandapowers(net, **options):
    """pandapower's tables, its thermal currents put right where perunit
    differs from them on purpose (thermal_current.py)."""
    theirs = copy.deepcopy(net)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sc.calc_sc(theirs, **options)
    return put_right(theirs, net, **options)


def assert_bus_results_equal(ours, theirs, fault, rtol=1e-9, buses=None):
    """Every column pandapower writes for the buses, as it writes it."""
    a, b = ours.res_bus_sc, theirs.res_bus_sc
    assert list(a.columns[: len(b.columns)]) == list(b.columns) and list(a.index) == list(b.index)
    if buses is not None:
        a, b = a.loc[buses], b.loc[buses]
    for column in b.columns:
        x, y = a[column].to_numpy(dtype=float), b[column].to_numpy(dtype=float)
        if fault == "1ph" and column in ("ip_ka", "ith_ka"):
            assert np.isnan(y).all()  # pandapower leaves them out for this fault
            continue
        assert np.allclose(x, y, rtol=rtol, atol=0.0), f"{column}: {x} against {y}"


# --- against pandapower ---------------------------------------------------------


@pytest.mark.parametrize("group", MODELLED + ["Dyd"])
@pytest.mark.parametrize("case", ["max", "min"])
@pytest.mark.parametrize("fault", ["1ph", "2ph"])
def test_the_currents_at_every_bus_and_in_every_branch_are_pandapowers(group, case, fault):
    net = station(group)
    options = dict(fault=fault, case=case, ip=True, ith=True)
    ours = copy.deepcopy(net)
    perunit.calc_sc(ours, **options)
    assert_bus_results_equal(ours, pandapowers(net, **options), fault)
    assert ours.res_bus_sc.ikss_ka.notna().all()
    # What pandapower writes per end of a branch is the positive-sequence
    # current times 3 (a line to earth) or sqrt(3) (two lines).
    factor = 3.0 if fault == "1ph" else np.sqrt(3.0)
    for bus in net.bus.index:
        options = dict(fault=fault, case=case, bus=int(bus), branch_results=True)
        ours, theirs = copy.deepcopy(net), pandapowers(net, **options)
        perunit.calc_sc(ours, **options)
        for table, ends in (("res_line_sc", ("from", "to")), ("res_trafo3w_sc", SIDES)):
            for end in ends:
                x = factor * ours[table][f"ikss_1_{end}_ka"].to_numpy(dtype=float)
                y = theirs[table][f"ikss_{end}_ka"].to_numpy(dtype=float)
                assert np.allclose(x, y, rtol=1e-8, atol=1e-10), f"fault at bus {bus}: {table}, {end}"


def test_a_fault_impedance_and_a_base_power_of_its_own_change_nothing_in_the_comparison():
    for group in ("YNynd", "Dynyn"):
        net = station(group)
        net.sn_mva = 10.0
        for fault in ("1ph", "2ph"):
            options = dict(fault=fault, r_fault_ohm=1.5, x_fault_ohm=0.5)
            ours = copy.deepcopy(net)
            perunit.calc_sc(ours, **options)
            assert_bus_results_equal(ours, pandapowers(net, **options), fault)


@pytest.mark.parametrize("out_of_service", [(0, 1), (2, 3), (4, 5)])
def test_a_winding_at_a_bus_out_of_service_is_left_out_as_in_pandapower(out_of_service):
    # the terminals of such a winding are open; a delta closes in itself all the same
    for group in MODELLED + ["Dyd"]:
        net = station(group)
        net.bus.loc[list(out_of_service), "in_service"] = False
        ours = copy.deepcopy(net)
        perunit.calc_sc(ours, fault="1ph")
        in_service = [int(b) for b in net.bus.index[net.bus.in_service]]
        assert_bus_results_equal(ours, pandapowers(net, fault="1ph"), "1ph", buses=in_service)
        assert ours.res_bus_sc.ikss_ka[list(out_of_service)].isna().all()


@pytest.mark.parametrize("fault", ["1ph", "2ph", "2ph-g"])
def test_the_side_at_a_bus_out_of_service_is_nan_and_the_row_of_its_neutral_not_in_effect(fault):
    # The 20 kV buses out of service: the medium-voltage winding is not
    # there, nor the impedance at its neutral.
    net = station("YNynd")
    neutral(net, "mv", rn_ohm=8.0, xn_ohm=2.0, index=4)
    neutral(net, "hv", rn_ohm=3.0, index=5)
    net.bus.loc[[2, 3], "in_service"] = False
    perunit.calc_sc(net, 0, fault=fault, branch_results=True)
    row = net.res_trafo3w_sc.loc[0]
    for name in ("a", "b", "c", "e", "1", "2"):
        for unit in ("ka", "degree"):
            assert np.isnan(row[f"ikss_{name}_mv_{unit}"]), (name, unit)
            assert np.isfinite(row[f"ikss_{name}_hv_{unit}"]) and np.isfinite(row[f"ikss_{name}_lv_{unit}"]), (name, unit)
    assert row.ikss_1_hv_ka > 0.01 and np.isfinite(row.ikss_ka)
    assert net.res_earthing_sc.loc[4].isna().all()
    if fault == "2ph":  # no current to earth; the zero sequence is not read, and no row is in effect
        assert row.ikss_e_hv_ka == 0.0 and net.res_earthing_sc.loc[5].isna().all()
    else:
        assert row.ikss_e_hv_ka > 0.01
        assert net.res_earthing_sc.ikss_e_ka[5] == pytest.approx(row.ikss_e_hv_ka, rel=1e-12)
        assert net.res_earthing_sc.vm_n_kv[5] == pytest.approx(3.0 * row.ikss_e_hv_ka, rel=1e-12)
    # the same network without the row of the absent winding
    without = copy.deepcopy(net)
    without["earthing"] = net.earthing.loc[[5]]
    perunit.calc_sc(without, 0, fault=fault, branch_results=True)
    assert without.res_bus_sc.equals(net.res_bus_sc) and without.res_trafo3w_sc.equals(net.res_trafo3w_sc)


def test_pandapower_has_seventeen_of_the_twentyseven_triples():
    served = [group for group in ALL if group.lower() in {g.lower() for g in MODELLED + OPEN}]
    assert len(ALL) == 27 and len(served) == 17
    for group in ALL:
        if group in served:
            pandapowers(terminals(group), fault="1ph")
        else:
            with pytest.raises(UserWarning, match="not supported"):
                pandapowers(terminals(group), fault="1ph")
        perunit.calc_sc(terminals(group), fault="1ph")  # perunit has all of them


def test_the_correction_factor_of_the_zero_sequence_is_that_of_the_rated_values():
    # A characteristic gives the positive sequence other short-circuit
    # voltages at the tap position. pandapower takes K_T of the zero
    # sequence from the rated values all the same, and so does perunit.
    net = station("YNynd", tap_side="hv", tap_pos=1, tap_neutral=0, tap_min=-2, tap_max=2, tap_step_percent=1.5)
    net.trafo3w["tap_dependency_table"] = True
    net.trafo3w["id_characteristic_table"] = 0
    net["trafo_characteristic_table"] = pd.DataFrame(
        {
            "id_characteristic": [0, 0, 0], "step": [-1, 0, 1], "voltage_ratio": [0.985, 1.0, 1.015],
            "angle_deg": [0.0, 0.0, 0.0], "vk_percent": [np.nan] * 3, "vkr_percent": [np.nan] * 3,
            "vk_hv_percent": [10.0, 10.5, 12.0], "vkr_hv_percent": [0.4, 0.4, 0.45],
            "vk_mv_percent": [6.2, 6.5, 7.0], "vkr_mv_percent": [0.35, 0.35, 0.4],
            "vk_lv_percent": [16.0, 17.0, 19.0], "vkr_lv_percent": [0.5, 0.5, 0.55],
        }
    )  # fmt: skip
    plain = station("YNynd")
    for case in ("max", "min"):
        ours, without = copy.deepcopy(net), copy.deepcopy(plain)
        perunit.calc_sc(ours, fault="1ph", case=case)
        perunit.calc_sc(without, fault="1ph", case=case)
        assert_bus_results_equal(ours, pandapowers(net, fault="1ph", case=case), "1ph")
        # the table is read: the positive sequence is another, the zero sequence is not
        assert not np.allclose(ours.res_bus_sc.xk_ohm, without.res_bus_sc.xk_ohm, rtol=1e-3)
        assert np.allclose(ours.res_bus_sc.xk0_ohm, without.res_bus_sc.xk0_ohm, rtol=1e-12)


# --- by a nodal calculation -----------------------------------------------------


def by_hand(net, case, zn=(0.0, 0.0, 0.0), opened=()):
    """The positive- and the zero-sequence impedance in ohm at the three
    terminals of the transformer of `terminals`, and for a zero-sequence
    current of 1 A into each terminal the current through each neutral in A.

    A nodal calculation in ohm with four nodes: the three buses and the
    star point of the transformer, which is put at the rated voltage of the
    high-voltage winding. From the data alone:

    * A pair of windings has its short-circuit voltage in percent of the
      smaller of its two ratings. `K_T = 0.95 * 1.1 / (1 + 0.6 x_T)` of the
      positive-sequence values of the pair multiplies both sequences, for
      the highest currents only.
    * The star: each leg is half of the two pairs its winding is in, less
      the third, in ohm at the rated voltage of the high-voltage winding.
    * Positive sequence: every leg joins the star point to its bus through
      the ideal ratio of the rated voltages.
    * Zero sequence: the leg of an earthed star (YN) does the same, with
      three times its neutral impedance `zn` in series, which is in ohm at
      its own winding; the leg of a delta joins the star point to earth;
      an isolated star, or an earthed one whose neutral is `opened`, does
      nothing.
    * A feeder: `Z1 = c Un^2 / S"k` split by `R/X`; `X0 = x0x X1`,
      `R0 = r0x0 X0`.
    """
    t = net.trafo3w.iloc[0]
    rated = np.array([t.vn_hv_kv, t.vn_mv_kv, t.vn_lv_kv])
    rating = np.array([t.sn_hv_mva, t.sn_mv_mva, t.sn_lv_mva])
    smaller = np.array([min(rating[0], rating[1]), min(rating[1], rating[2]), min(rating[0], rating[2])])
    vk = np.array([t.vk_hv_percent, t.vk_mv_percent, t.vk_lv_percent])
    vkr = np.array([t.vkr_hv_percent, t.vkr_mv_percent, t.vkr_lv_percent])
    vk0 = np.array([t.vk0_hv_percent, t.vk0_mv_percent, t.vk0_lv_percent])
    vkr0 = np.array([t.vkr0_hv_percent, t.vkr0_mv_percent, t.vkr0_lv_percent])
    k_t = 0.95 * 1.1 / (1 + 0.6 * np.sqrt(vk**2 - vkr**2) / 100) if case == "max" else np.ones(3)

    def star(z, r):
        hm, ml, hl = (r + 1j * np.sqrt(z**2 - r**2)) * k_t / 100 * rated[0] ** 2 / smaller
        return np.array([hm + hl - ml, hm + ml - hl, hl + ml - hm]) / 2

    ratio = rated[0] / rated  # a voltage at a bus is this many times itself at the star point
    connection = windings(t.vector_group)
    buses = [int(t.hv_bus), int(t.mv_bus), int(t.lv_bus)]
    y1, y0 = np.zeros((4, 4), dtype=complex), np.zeros((4, 4), dtype=complex)
    legs = []  # of the zero sequence: the winding and its impedance
    earthed = set()  # the nodes with a connection to earth in the zero sequence
    for k, (z1, z0) in enumerate(zip(star(vk, vkr), star(vk0, vkr0))):
        through = [(y1, z1)]
        if connection[k] == "yn" and SIDES[k] not in opened:
            z0 = z0 + 3 * zn[k] * ratio[k] ** 2
            through.append((y0, z0))
            legs.append((k, z0))
        elif connection[k] == "d":
            y0[3, 3] += 1 / z0
            earthed.add(3)
        for y, z in through:
            y[3, 3] += 1 / z
            y[k, k] += ratio[k] ** 2 / z
            y[3, k] -= ratio[k] / z
            y[k, 3] -= ratio[k] / z
    c = 1.1 if case == "max" else 1.0
    for _, feeder in net.ext_grid.iterrows():
        k = buses.index(int(feeder.bus))
        x1 = c * net.bus.vn_kv[int(feeder.bus)] ** 2 / feeder[f"s_sc_{case}_mva"] / np.hypot(1.0, feeder[f"rx_{case}"])
        y1[k, k] += 1 / complex(feeder[f"rx_{case}"] * x1, x1)
        x0 = feeder[f"x0x_{case}"] * x1
        y0[k, k] += 1 / complex(feeder[f"r0x0_{case}"] * x0, x0)
        earthed.add(k)
    # Zero-sequence current returns from the nodes that a leg joins to an
    # earthed one, and from no other: those have no equation.
    reached = set(earthed)
    while True:
        more = {node for k, _ in legs for node in (k, 3) if {k, 3} & reached} - reached
        if not more:
            break
        reached |= more
    kept = sorted(reached)
    z1 = np.linalg.inv(y1)
    z0 = np.full((4, 4), np.inf, dtype=complex)
    z0[np.ix_(kept, kept)] = np.linalg.inv(y0[np.ix_(kept, kept)])
    # the voltages that 1 A into terminal `at` raises, and what then flows in each leg at its bus
    in_neutrals = np.zeros((3, 3))
    for at in range(3):
        if np.isinf(z0[at, at]):
            continue
        v = np.where(np.isinf(z0[:, at]), 0.0, z0[:, at])
        for k, z in legs:
            in_neutrals[at, k] = 3 * abs((v[3] - ratio[k] * v[k]) / z * ratio[k])
    return np.diag(z1)[:3], np.diag(z0)[:3], in_neutrals


def expected_currents(net, case, z1, z0, k):
    """The currents in kA of the three kinds of fault at terminal `k` from
    the sequence impedances there, with `Z2 = Z1`: the faulted line and the
    current into earth of a line-to-earth fault; the line-to-line fault;
    lines b and c and the current into earth of a line-to-line-to-earth
    fault."""
    e = (1.1 if case == "max" else 1.0) * net.bus.vn_kv.iloc[k] / np.sqrt(3.0)
    a = np.exp(2j * np.pi / 3)
    two = np.sqrt(3.0) * e / abs(2 * z1)
    if np.isinf(z0):
        return dict(one=0.0, two=two, both=(two, two), earth=0.0)
    i1 = e / (z1 + z1 * z0 / (z1 + z0))
    i2, i0 = -i1 * z0 / (z1 + z0), -i1 * z1 / (z1 + z0)
    both = (abs(i0 + a * a * i1 + a * i2), abs(i0 + a * i1 + a * a * i2))
    return dict(one=3 * e / abs(2 * z1 + z0), two=two, both=both, earth=3 * abs(i0))


def assert_as_by_hand(net, case, z1, z0):
    """`res_bus_sc` of the three kinds of fault against the impedances found by hand."""
    tables = {}
    for fault in ("1ph", "2ph", "2ph-g"):
        ours = copy.deepcopy(net)
        perunit.calc_sc(ours, fault=fault, case=case)
        tables[fault] = ours.res_bus_sc
    one, two, both = tables["1ph"], tables["2ph"], tables["2ph-g"]
    for k in range(3):
        expected = expected_currents(net, case, z1[k], z0[k], k)
        assert complex(one.rk_ohm[k], one.xk_ohm[k]) == pytest.approx(z1[k], rel=1e-9)
        if np.isinf(z0[k]):
            assert np.isinf(one.rk0_ohm[k]) and np.isinf(one.xk0_ohm[k]) and one.zero_path[k] == 0
        else:
            assert complex(one.rk0_ohm[k], one.xk0_ohm[k]) == pytest.approx(z0[k], rel=1e-9)
            assert one.zero_path[k] == 2
        assert one.ikss_ka[k] == pytest.approx(expected["one"], rel=1e-9, abs=1e-12)
        assert one.ikss_e_ka[k] == pytest.approx(expected["one"], rel=1e-9, abs=1e-12)
        assert two.ikss_ka[k] == pytest.approx(expected["two"], rel=1e-9)
        assert both.ikss_b_ka[k] == pytest.approx(expected["both"][0], rel=1e-9)
        assert both.ikss_c_ka[k] == pytest.approx(expected["both"][1], rel=1e-9)
        assert both.ikss_ka[k] == pytest.approx(max(expected["both"]), rel=1e-9)
        assert both.ikss_e_ka[k] == pytest.approx(expected["earth"], rel=1e-9, abs=1e-12)
        assert both.ikss_a_ka[k] == pytest.approx(0.0, abs=1e-9)


@pytest.mark.parametrize("case", ["max", "min"])
@pytest.mark.parametrize("fed", [(0, 1, 2), (0,), (1, 2)])
def test_every_triple_of_earthed_star_star_and_delta_by_a_nodal_calculation(case, fed):
    has = {group.lower() for group in MODELLED + OPEN}
    for group in ALL:
        net = terminals(group, fed)
        z1, z0, _ = by_hand(net, case)
        # Where pandapower has the group, the calculation by hand is
        # pandapower's; but for YNyy with nothing else at its 110 kV bus,
        # which has the test after this one.
        if group.lower() in has and not (group == "YNyy" and 0 not in fed):
            theirs = pandapowers(net, fault="1ph", case=case).res_bus_sc
            for k in range(3):
                assert complex(theirs.rk_ohm[k], theirs.xk_ohm[k]) == pytest.approx(z1[k], rel=1e-9)
                if np.isinf(z0[k]):  # pandapower keeps a path of 1e20: no current
                    assert theirs.ikss_ka[k] < 1e-12
                else:
                    assert complex(theirs.rk0_ohm[k], theirs.xk0_ohm[k]) == pytest.approx(z0[k], rel=1e-9)
        assert_as_by_hand(net, case, z1, z0)


@pytest.mark.parametrize("case", ["max", "min"])
def test_a_star_point_that_floats_has_no_rows_where_pandapower_hangs_it_on_1e20(case):
    # YNyy with feeders at 20 and at 10 kV and nothing else at 110 kV: no
    # second winding answers the earthed star, so the transformer is open
    # and each bus has its own feeder and nothing more, as with Yyy.
    # pandapower keeps the leg of the earthed star. It then hangs, with the
    # star point and the 110 kV bus, on the two impedances of 1e20 that
    # stand for the open legs, and the matrix that holds this is badly
    # conditioned: on the machine this was written on pandapower 3.5.6 gave
    # the currents of the two buses joined at the star point, 16.6 kA where
    # 13.9 kA flow at 20 kV and 25.3 kA where 15.8 kA flow at 10 kV. That is
    # rounding and may come out otherwise elsewhere, so it is not asserted.
    net = terminals("YNyy", fed=(1, 2))
    ours = copy.deepcopy(net)
    perunit.calc_sc(ours, fault="1ph", case=case)
    table = ours.res_bus_sc
    assert table.ikss_ka[0] == 0.0 and np.isinf(table.xk0_ohm[0]) and table.zero_path[0] == 0
    c = 1.1 if case == "max" else 1.0
    for k, vn_kv in ((1, 20.0), (2, 10.0)):
        # the zero sequence of the feeder alone: X1 = c Un^2 / S"k at its R/X, X0 = x0x X1, R0 = r0x0 X0
        feeder = FEEDERS[k]
        x0 = feeder[f"x0x_{case}"] * c * vn_kv**2 / feeder[f"s_sc_{case}_mva"] / np.hypot(1.0, feeder[f"rx_{case}"])
        assert complex(table.rk0_ohm[k], table.xk0_ohm[k]) == pytest.approx(complex(feeder[f"r0x0_{case}"] * x0, x0), rel=1e-9)
    # pandapower has the same circuit right where it keeps no leg
    assert_bus_results_equal(ours, pandapowers(terminals("Yyy", fed=(1, 2)), fault="1ph", case=case), "1ph", buses=[1, 2])
    # and the calculation by hand has the currents of the three kinds of fault
    z1, z0, _ = by_hand(net, case)
    assert_as_by_hand(net, case, z1, z0)


@pytest.mark.parametrize("case", ["max", "min"])
def test_impedances_at_the_neutrals_by_a_nodal_calculation(case):
    # pandapower has no place for them: every earthed star of the group has
    # its own impedance, in ohm at its own winding
    zn = (complex(40.0, 5.0), complex(8.0, 2.0), complex(0.0, 6.0))
    for group in ("YNynyn", "YNynd", "YNdyn", "Dynyn", "YNyny", "Yynyn", "Dynd", "YNdd"):
        for fed in ((0, 1, 2), (0,)):
            net = terminals(group, fed)
            earthed = [k for k, letters in enumerate(windings(group)) if letters == "yn"]
            for k in earthed:
                neutral(net, SIDES[k], zn[k].real, zn[k].imag, index=10 + k)
            z1, z0, in_neutrals = by_hand(net, case, zn)
            _, bolted, _ = by_hand(net, case)
            assert_as_by_hand(net, case, z1, z0)
            if fed == (0, 1, 2):  # the impedances count: the zero sequence is another without them
                assert any(abs(z0[k] - bolted[k]) > 1e-3 * abs(bolted[k]) for k in range(3))
            # What each neutral carries, and the voltage it raises there:
            # three times the zero-sequence current of its winding.
            for at in range(3):
                ours = copy.deepcopy(net)
                perunit.calc_sc(ours, at, fault="1ph", case=case, branch_results=True)
                i0 = ours.res_bus_sc.ikss_ka[at] / 3
                for k in earthed:
                    current = ours.res_earthing_sc.ikss_e_ka[10 + k]
                    assert current == pytest.approx(i0 * in_neutrals[at, k], rel=1e-9, abs=1e-12)
                    assert current == pytest.approx(ours.res_trafo3w_sc[f"ikss_e_{SIDES[k]}_ka"][0], rel=1e-12, abs=1e-15)
                    assert ours.res_earthing_sc.vm_n_kv[10 + k] == pytest.approx(current * abs(zn[k]), rel=1e-12)


@pytest.mark.parametrize("case", ["max", "min"])
def test_an_open_neutral_by_a_nodal_calculation(case):
    for group, side in (("YNynyn", "mv"), ("YNynd", "hv"), ("Dynyn", "lv"), ("YNynyn", "hv")):
        for fed in ((0, 1, 2), (0,)):
            net = terminals(group, fed)
            neutral(net, side, rn_ohm=5.0, closed=False)
            z1, z0, _ = by_hand(net, case, opened=(side,))
            assert_as_by_hand(net, case, z1, z0)


@pytest.mark.parametrize("case", ["max", "min"])
def test_two_transformers_each_with_its_own_neutral_impedance_by_hand(case):
    # Two transformers alike, side by side, in Yyn0d5: of each only the
    # 20 kV winding and the delta carry zero-sequence current, so each is
    # one impedance to earth at the 20 kV bus, the pair medium-low with
    # three times the impedance at its own neutral. Their labels are not
    # their positions, and the rows name them out of order.
    net = terminals("Yyn0d5", fed=(0, 1), index=7)
    add_transformer(net, list(net.bus.index), "Yyn0d5", index=3)
    zn = {3: complex(8.0, 2.0), 7: complex(1.0, 5.0)}
    net["earthing"] = pd.DataFrame(
        {
            "element_type": ["trafo3w", "trafo3w"], "element": [3, 7], "side": ["mv", "mv"],
            "rn_ohm": [zn[3].real, zn[7].real], "xn_ohm": [zn[3].imag, zn[7].imag],
        },
        index=[11, 12],
    )  # fmt: skip
    perunit.calc_sc(net, 1, fault="1ph", case=case, branch_results=True)
    # The pair medium-low in ohm at 21 kV, on the smaller rating of 25 MVA,
    # with K_T of its positive-sequence values for the highest currents.
    t = TRANSFORMER
    k_t = 0.95 * 1.1 / (1 + 0.6 * np.sqrt(t["vk_mv_percent"] ** 2 - t["vkr_mv_percent"] ** 2) / 100) if case == "max" else 1.0
    pair = complex(t["vkr0_mv_percent"], np.sqrt(t["vk0_mv_percent"] ** 2 - t["vkr0_mv_percent"] ** 2)) / 100 * k_t * 21.0**2 / 25.0
    to_earth = {label: pair + 3 * zn[label] for label in zn}
    # the 20 kV feeder: X1 = c Un^2 / S"k at its R/X, X0 = x0x X1, R0 = r0x0 X0
    feeder = FEEDERS[1]
    c = 1.1 if case == "max" else 1.0
    x0 = feeder[f"x0x_{case}"] * c * 20.0**2 / feeder[f"s_sc_{case}_mva"] / np.hypot(1.0, feeder[f"rx_{case}"])
    y0 = 1 / complex(feeder[f"r0x0_{case}"] * x0, x0) + 1 / to_earth[3] + 1 / to_earth[7]
    bus = net.res_bus_sc.loc[1]
    assert complex(bus.rk0_ohm, bus.xk0_ohm) == pytest.approx(1 / y0, rel=1e-9)
    # the current to earth divides by the admittances
    for row, label in ((11, 3), (12, 7)):
        expected = bus.ikss_ka * abs(1 / to_earth[label] / y0)
        assert net.res_earthing_sc.ikss_e_ka[row] == pytest.approx(expected, rel=1e-9)
        assert net.res_earthing_sc.vm_n_kv[row] == pytest.approx(expected * abs(zn[label]), rel=1e-9)
        assert net.res_trafo3w_sc.ikss_e_mv_ka[label] == pytest.approx(expected, rel=1e-9)
    assert net.res_earthing_sc.ikss_e_ka[11] < 0.8 * net.res_earthing_sc.ikss_e_ka[12]
    # a row for each of the two windings alike is not a row twice for one
    net.earthing.loc[12, "element"] = 3
    with pytest.raises(perunit.NetworkError, match=r"earthing\[12\]\.side"):
        perunit.calc_sc(net, 1, fault="1ph", case=case)


# --- against the two-winding transformer that is the same circuit ---------------


def two_windings(pair, group, fed, **neutral_impedance):
    """The two-winding transformer that the three-winding one of `terminals`
    is between the windings `pair` while its third winding carries nothing:
    the short-circuit voltages of that pair on the smaller of the two
    ratings. Where the vector group of two windings asks for a magnetising
    impedance, one of 1e12 times the short-circuit impedance stands for
    none."""
    name = {(0, 1): "hv", (1, 2): "mv", (0, 2): "lv"}[pair]
    t = TRANSFORMER
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 20.0, 10.0)]
    for k in fed:
        pp.create_ext_grid(net, b[k], **FEEDERS[k])
    high, low = (SIDES[k] for k in pair)
    pp.create_transformer_from_parameters(
        net, b[pair[0]], b[pair[1]], sn_mva=min(t[f"sn_{high}_mva"], t[f"sn_{low}_mva"]),
        vn_hv_kv=t[f"vn_{high}_kv"], vn_lv_kv=t[f"vn_{low}_kv"], vk_percent=t[f"vk_{name}_percent"],
        vkr_percent=t[f"vkr_{name}_percent"], pfe_kw=0.0, i0_percent=0.0,
        shift_degree=150.0 if "d" in group.lower() else 0.0, vector_group=group, vk0_percent=t[f"vk0_{name}_percent"],
        vkr0_percent=t[f"vkr0_{name}_percent"], mag0_percent=1e14, mag0_rx=0.0, si0_hv_partial=0.5, **neutral_impedance,
    )  # fmt: skip
    return net


@pytest.mark.parametrize(
    "three, pair, two, at",
    [
        # pandapower has none of these five for three windings
        ("Dyny", (0, 1), "Dyn", None),
        ("Dyyn", (0, 2), "Dyn", None),
        ("YNyny", (0, 1), "YNyn", None),
        ("YNyyn", (0, 2), "YNyn", None),
        ("Yynyn", (1, 2), "YNyn", None),
        # an impedance at the neutral, which pandapower has for two windings
        ("Dyny", (0, 1), "Dyn", "mv"),
        ("Dyyn", (0, 2), "Dyn", "lv"),
        ("YNdy", (0, 1), "YNd", "hv"),
        ("YNyd", (0, 2), "YNd", "hv"),
        ("Ydyn", (1, 2), "Dyn", "lv"),
    ],
)
@pytest.mark.parametrize("case", ["max", "min"])
def test_with_a_winding_that_carries_nothing_it_is_a_two_winding_transformer(three, pair, two, at, case):
    net = terminals(three, fed=pair)
    equivalent = two_windings(pair, two, pair)
    if at is not None:
        neutral(net, at, rn_ohm=12.0, xn_ohm=3.0)
        equivalent = two_windings(pair, two, pair, rn_ohm=12.0, xn_ohm=3.0)
    for fault in ("1ph", "2ph"):
        ours = copy.deepcopy(net)
        perunit.calc_sc(ours, fault=fault, case=case)
        theirs = pandapowers(equivalent, fault=fault, case=case)
        assert_bus_results_equal(ours, theirs, fault, buses=list(pair))
        assert (ours.res_bus_sc.ikss_ka[list(pair)] > 0.1).all()
    # the third winding: a star whose neutral is isolated, at a bus with nothing else
    ours = copy.deepcopy(net)
    perunit.calc_sc(ours, fault="1ph", case=case)
    third = ({0, 1, 2} - set(pair)).pop()
    assert ours.res_bus_sc.ikss_ka[third] == 0.0 and ours.res_bus_sc.zero_path[third] == 0


@pytest.mark.parametrize(
    "three, pair, two",
    [("Dyny", (0, 1), "Dyn"), ("Dyyn", (0, 2), "Dyn"), ("YNdy", (0, 1), "YNd"), ("YNyd", (0, 2), "YNd"),
     ("Ydyn", (1, 2), "Dyn"), ("YNyny", (0, 1), "YNyn"), ("Yynyn", (1, 2), "YNyn")],
)  # fmt: skip
def test_the_lines_and_the_voltages_are_those_of_the_two_winding_transformer(three, pair, two):
    # The currents of the three lines at both ends, with their angles, and
    # the voltages at both buses: what the tables of a two-winding
    # transformer hold, which are checked by hand and by ampere-turns in
    # tests/sequence_results.rs. Every winding is rated at the voltage of
    # its bus here, as the voltages need.
    net = terminals(three, fed=pair, vn_hv_kv=110.0, vn_mv_kv=20.0, vn_lv_kv=10.0)
    equivalent = two_windings(pair, two, pair)
    equivalent.trafo["vn_hv_kv"], equivalent.trafo["vn_lv_kv"] = net.bus.vn_kv[pair[0]], net.bus.vn_kv[pair[1]]
    # the angle of the second winding of the pair against the first
    angle = [0.0, *shifts(three)]
    equivalent.trafo["shift_degree"] = angle[pair[1]] - angle[pair[0]]

    def same(x, y, name, where=""):
        assert np.isnan(x) == np.isnan(y), name + where
        if name.endswith("_degree"):
            assert np.isnan(x) or abs((x - y + 180.0) % 360.0 - 180.0) < 1e-6, name + where
        else:
            assert np.isnan(x) or x == pytest.approx(y, rel=1e-9, abs=1e-9), name + where

    compared = 0
    for fault in ("1ph", "2ph", "2ph-g"):
        for at in pair:
            perunit.calc_sc(net, at, fault=fault, branch_results=True)
            perunit.calc_sc(equivalent, at, fault=fault, branch_results=True)
            three_windings, two_windings_ = net.res_trafo3w_sc.loc[0], equivalent.res_trafo_sc.loc[0]
            for end, side in zip(("hv", "lv"), (SIDES[k] for k in pair)):
                for name in ("a", "b", "c", "e", "1", "2"):
                    magnitude = two_windings_[f"ikss_{name}_{end}_ka"]
                    same(three_windings[f"ikss_{name}_{side}_ka"], magnitude, f"ikss_{name}_{side}_ka")
                    if magnitude > 1e-6:
                        same(three_windings[f"ikss_{name}_{side}_degree"], two_windings_[f"ikss_{name}_{end}_degree"], f"ikss_{name}_{side}_degree")
                        compared += 1
            for bus in pair:
                for name in net.res_bus_v_sc.columns:
                    x, y = net.res_bus_v_sc[name][bus], equivalent.res_bus_v_sc[name][bus]
                    magnitude = equivalent.res_bus_v_sc[name.replace("va_", "vm_").replace("_degree", "_pu")][bus]
                    if not (name.endswith("_degree") and magnitude < 1e-6):  # nothing has no angle
                        same(x, y, name, f" at bus {bus}")
    assert compared > 20


@pytest.mark.parametrize(
    "group, side, same_as",
    [("YNynd", "mv", "YNyd"), ("YNynd", "hv", "Yynd"), ("YNdyn", "lv", "YNdy"), ("YNdyn", "hv", "Ydyn"), ("YNyd", "hv", "Yyd")],
)
@pytest.mark.parametrize("case", ["max", "min"])
def test_an_open_neutral_is_the_vector_group_with_an_isolated_star(group, side, same_as, case):
    net = station(group)
    neutral(net, side, rn_ohm=3.0, closed=False)
    ours = copy.deepcopy(net)
    perunit.calc_sc(ours, fault="1ph", case=case)
    assert_bus_results_equal(ours, pandapowers(station(same_as), fault="1ph", case=case), "1ph")
    # a row out of service is no row: the neutral is earthed as the vector group says
    net.earthing["in_service"] = False
    ours = copy.deepcopy(net)
    perunit.calc_sc(ours, fault="1ph", case=case)
    assert_bus_results_equal(ours, pandapowers(station(group), fault="1ph", case=case), "1ph")


# --- what the tables hold -------------------------------------------------------


def test_the_tables_of_a_three_winding_transformer_in_an_unbalanced_fault():
    net = station("YNyn0d5")  # clock numbers are read, and checked against the phase shifts
    neutral(net, "mv", rn_ohm=10.0, index=7)
    perunit.calc_sc(net, 5, fault="1ph", branch_results=True)
    t = net.res_trafo3w_sc
    assert list(t.index) == [0] and t.columns[0] == "ikss_ka" and len(t.columns) == 37
    for side in SIDES:
        for name in ("a", "b", "c", "e", "1", "2"):
            assert f"ikss_{name}_{side}_ka" in t and f"ikss_{name}_{side}_degree" in t
    row = t.loc[0]
    # A fault at 10 kV, behind the delta: its zero-sequence current returns
    # through the 10 kV feeder, and none of it is at any terminal of the
    # transformer.
    assert net.res_bus_sc.zero_path[5] == 2
    assert (row.ikss_e_hv_ka, row.ikss_e_mv_ka, row.ikss_e_lv_ka) == (0.0, 0.0, 0.0)
    # The positive and the negative sequence come through it alike: 2 : 1 : 1
    # in the lines at 10 kV, and in two lines only at 110 and at 20 kV.
    lines = np.sort(row[[f"ikss_{p}_lv_ka" for p in "abc"]].to_numpy(dtype=float))
    assert row.ikss_1_lv_ka > 0.1 and row.ikss_2_lv_ka == pytest.approx(row.ikss_1_lv_ka, rel=1e-12)
    assert lines == pytest.approx(np.array([1.0, 1.0, 2.0]) * row.ikss_1_lv_ka, rel=1e-9)
    for side in ("hv", "mv"):
        lines = np.sort(row[[f"ikss_{p}_{side}_ka" for p in "abc"]].to_numpy(dtype=float))
        assert lines[0] == pytest.approx(0.0, abs=1e-9)
        assert lines[1:] == pytest.approx(np.sqrt(3.0) * row[f"ikss_1_{side}_ka"], rel=1e-9)
    assert row.ikss_ka == pytest.approx(max(row[f"ikss_{p}_{s}_ka"] for p in "abc" for s in SIDES), rel=1e-12)
    # A fault at 20 kV: the neutral of the 20 kV winding carries what its
    # winding takes, which is what the line at its terminals brings.
    perunit.calc_sc(net, 3, fault="1ph", branch_results=True)
    row = net.res_trafo3w_sc.loc[0]
    assert row.ikss_e_mv_ka > 0.1 and row.ikss_e_hv_ka > 0.01 and row.ikss_e_lv_ka == 0.0
    assert list(net.res_earthing_sc.index) == [7]
    assert net.res_earthing_sc.ikss_e_ka[7] == pytest.approx(row.ikss_e_mv_ka, rel=1e-12)
    assert net.res_earthing_sc.vm_n_kv[7] == pytest.approx(10.0 * row.ikss_e_mv_ka, rel=1e-12)
    assert row.ikss_e_mv_ka == pytest.approx(net.res_line_sc.ikss_e_from_ka[1], rel=1e-9)
    # no voltages where a winding is off its nominal ratio, as for three-phase faults
    assert net.res_bus_v_sc.isna().all().all()
    # an open neutral carries nothing and is no row in effect
    net.earthing["closed"] = False
    perunit.calc_sc(net, 3, fault="1ph", branch_results=True)
    assert net.res_trafo3w_sc.ikss_e_mv_ka[0] == 0.0 and np.isnan(net.res_earthing_sc.ikss_e_ka[7])


def test_what_a_line_brings_to_a_terminal_the_winding_takes():
    # Kirchhoff's law at the three terminals, where a line and a winding
    # meet and nothing else: for each line and for the residual current,
    # with the angles, from the tables alone.
    def phasor(row, name):
        return row[f"{name}_ka"] * np.exp(1j * np.radians(row[f"{name}_degree"]))

    compared = 0
    for group in ("YNyn0d5", "Dyn5yn5", "YNd5yn0", "YNynyn", "Yyn0d5", "YNyn6d11"):
        net = station(group)
        if group == "YNyn6d11":
            net.trafo3w["shift_mv_degree"], net.trafo3w["shift_lv_degree"] = 180.0, 330.0
        for fault in ("1ph", "2ph", "2ph-g"):
            for at in (0, 3, 5):
                perunit.calc_sc(net, at, fault=fault, branch_results=True)
                winding = net.res_trafo3w_sc.loc[0]
                for side, line, end in (("hv", 0, "to"), ("mv", 1, "from"), ("lv", 2, "from")):
                    for name in ("a", "b", "c", "e", "1", "2"):
                        taken = phasor(winding, f"ikss_{name}_{side}")
                        brought = phasor(net.res_line_sc.loc[line], f"ikss_{name}_{end}")
                        assert abs(taken + brought) <= 1e-9 * max(abs(brought), 1e-3), (group, fault, at, side, name)
                        compared += abs(brought) > 1e-3
    assert compared > 500


# Voltage levels for a transformer rated at the nominal voltages of its
# buses. But for the first, the ratio of a winding is 1 to rounding only:
# (110 / 6) * (6 / 110) and (110 / 30) * (30 / 110) are one bit short of it.
LEVELS = [(110.0, 20.0, 10.0), (110.0, 20.0, 6.0), (110.0, 30.0, 10.0), (220.0, 110.0, 30.0), (110.0, 30.0, 6.3)]


@pytest.mark.parametrize("levels", LEVELS)
def test_the_voltages_behind_a_three_winding_transformer(levels):
    # Every winding at the voltage of its bus, as the voltages need, and
    # nothing connected at the two lower voltages: no current in the
    # transformer in the positive and the negative sequence, so both buses
    # have the voltages of the faulted bus, turned by the delta at the
    # lowest voltage. In per unit nothing of it depends on the levels.
    hv_kv, mv_kv, lv_kv = levels
    net = terminals("YNyn0d5", fed=(0,), levels=levels, vn_hv_kv=hv_kv, vn_mv_kv=mv_kv, vn_lv_kv=lv_kv)
    perunit.calc_sc(net, 0, fault="1ph", branch_results=True)
    v = net.res_bus_v_sc

    def wrap(angle):
        return (angle + 180.0) % 360.0 - 180.0

    assert v.vm_a_pu[0] == pytest.approx(0.0, abs=1e-12)
    for sequence in ("1", "2"):
        assert v[f"vm_{sequence}_pu"].to_numpy() == pytest.approx(v[f"vm_{sequence}_pu"][0], rel=1e-12)
        assert wrap(v[f"va_{sequence}_degree"][1] - v[f"va_{sequence}_degree"][0]) == pytest.approx(0.0, abs=1e-9)
    # the positive sequence is turned back by 150 degrees, the negative forward
    assert wrap(v.va_1_degree[2] - v.va_1_degree[0] + 150.0) == pytest.approx(0.0, abs=1e-9)
    assert wrap(v.va_2_degree[2] - v.va_2_degree[0] - 150.0) == pytest.approx(0.0, abs=1e-9)
    # The zero sequence: the bus of the medium-voltage winding has that of
    # the star point, which the delta holds below that of the faulted bus;
    # behind the delta the neutral floats.
    assert 0 < v.vm_0_pu[1] < v.vm_0_pu[0]
    assert np.isnan(v.vm_0_pu[2]) and np.isnan(v.vm_a_pu[2]) and net.res_bus_sc.ikss_ka[0] > 1
    # The star point lies between the leg of the 110 kV winding and that of
    # the delta, which divide the zero-sequence voltage of the 110 kV bus.
    # The pairs high-medium, medium-low and high-low, each with its K_T, on
    # the smaller rating of the two windings: 40, 25 and 25 MVA.
    t = net.trafo3w.iloc[0]
    hm, ml, hl = (
        complex(r0, np.sqrt(z0**2 - r0**2)) * 0.95 * 1.1 / (1 + 0.6 * np.sqrt(z**2 - r**2) / 100) / smaller
        for z0, r0, z, r, smaller in (
            (t.vk0_hv_percent, t.vkr0_hv_percent, t.vk_hv_percent, t.vkr_hv_percent, 40.0),
            (t.vk0_mv_percent, t.vkr0_mv_percent, t.vk_mv_percent, t.vkr_mv_percent, 25.0),
            (t.vk0_lv_percent, t.vkr0_lv_percent, t.vk_lv_percent, t.vkr_lv_percent, 25.0),
        )
    )
    high, low = (hm + hl - ml) / 2, (hl + ml - hm) / 2
    assert v.vm_0_pu[1] / v.vm_0_pu[0] == pytest.approx(abs(low / (high + low)), rel=1e-9)
    # and the voltages of the sound lines at the faulted bus, from the
    # sequence impedances there: U0 = -Z0 I0, U1 = c - Z1 I0, U2 = -Z1 I0
    bus = net.res_bus_sc.loc[0]
    z1, z0 = complex(bus.rk_ohm, bus.xk_ohm), complex(bus.rk0_ohm, bus.xk0_ohm)
    e = 1.1 * hv_kv / np.sqrt(3.0)
    i0 = e / (2 * z1 + z0)
    a = np.exp(2j * np.pi / 3)
    line_b = -z0 * i0 + a * a * (e - z1 * i0) + a * (-z1 * i0)
    assert v.vm_b_pu[0] == pytest.approx(abs(line_b) / (hv_kv / np.sqrt(3.0)), rel=1e-9)
    assert v.vm_0_pu[0] == pytest.approx(abs(z0 * i0) / (hv_kv / np.sqrt(3.0)), rel=1e-9)


def test_the_new_data_change_no_power_flow_and_no_three_phase_fault():
    # ADR-0010: what perunit adds to a network leaves what is checked against pandapower as it is.
    plain = station("YNynd")
    plain.trafo3w.drop(columns=[c for c in plain.trafo3w.columns if "0_" in c and c.startswith("vk")], inplace=True)
    plain.trafo3w.drop(columns=["vector_group"], inplace=True)
    pp.create_impedance(plain, 2, 3, rft_pu=0.02, xft_pu=0.1, sn_mva=40.0)
    pp.create_load(plain, 3, 5.0, 1.0)
    full = station("YNynd")
    pp.create_impedance(
        full, 2, 3, rft_pu=0.02, xft_pu=0.1, sn_mva=40.0, rft0_pu=0.05, xft0_pu=0.3, rtf0_pu=0.07, xtf0_pu=0.35,
        gf0_pu=0.001, bf0_pu=0.002, gt0_pu=0.0, bt0_pu=0.004,
    )  # fmt: skip
    pp.create_load(full, 3, 5.0, 1.0)
    neutral(full, "hv", rn_ohm=40.0)
    neutral(full, "mv", closed=False)
    full.earthing["in_service"] = [True, True]
    for net in (plain, full):
        net.ext_grid.loc[1:, "in_service"] = False  # one reference for the power flow
        perunit.runpp(net)
    for table in ("res_bus", "res_line", "res_trafo3w", "res_impedance", "res_ext_grid"):
        assert plain[table].equals(full[table]), table
    for net in (plain, full):
        perunit.calc_sc(net, 3, branch_results=True, ip=True, ith=True)
    for table in ("res_bus_sc", "res_line_sc", "res_trafo3w_sc"):
        assert plain[table].equals(full[table]), table
    # and they are read where they belong
    perunit.calc_sc(full, fault="1ph")
    with pytest.raises(perunit.NetworkError, match="rft0_pu|vector_group"):
        perunit.calc_sc(plain, fault="1ph")


# --- what is refused ------------------------------------------------------------


def test_what_a_three_winding_transformer_lacks_or_cannot_be_is_named():
    for column in ("vk0_hv_percent", "vkr0_mv_percent", "vector_group"):
        net = station("YNynd")
        net.trafo3w[column] = None if column == "vector_group" else np.nan
        for fault in ("1ph", "2ph-g"):
            with pytest.raises(perunit.NetworkError, match=rf"trafo3w\[0\].*{column}"):
                perunit.calc_sc(net, fault=fault)
        perunit.calc_sc(net, fault="2ph")  # needs none of it
        perunit.calc_sc(net)
    # and none of it where the vector group passes no zero-sequence current
    net = station("Yyd")
    net.trafo3w.drop(columns=["vk0_hv_percent", "vkr0_lv_percent"], inplace=True)
    perunit.calc_sc(net, fault="1ph")
    for group, what in (("YNznd", "zigzag"), ("YNa0d5", "auto-connected"), ("ZNynd", "zigzag")):
        net = station("YNynd")
        net.trafo3w["vector_group"] = group
        with pytest.raises(perunit.NetworkError, match=rf"trafo3w\[0\].*{what}"):
            perunit.calc_sc(net, fault="1ph")
    for group in ("YNd", "star-star-delta", "YNyndd", "YN5ynd"):
        net = station("YNynd")
        net.trafo3w["vector_group"] = group
        with pytest.raises(perunit.NetworkError, match=r"trafo3w\[0\].*vector_group"):
            perunit.calc_sc(net, fault="1ph")


def test_a_phase_shift_that_contradicts_the_vector_group_of_three_windings_is_refused():
    cases = [
        ("YNynd", (0.0, 0.0), "shift_lv_degree"),  # a star against a delta: odd
        ("YNdyn", (0.0, 0.0), "shift_mv_degree"),
        ("YNyn0d5", (0.0, 330.0), "shift_lv_degree"),  # the clock number
        ("YNyn6d5", (0.0, 150.0), "shift_mv_degree"),
        ("YNynd", (60.0, 150.0), "shift_mv_degree"),  # two earthed stars: 0 or 180 degrees
        ("Dynyn", (30.0, 150.0), "shift_lv_degree"),  # also between the second and the third
        ("YNynd", (0.0, 145.0), "shift_lv_degree"),
    ]
    for group, (shift_mv, shift_lv), column in cases:
        net = station("YNynd")
        net.trafo3w["vector_group"] = group
        net.trafo3w["shift_mv_degree"], net.trafo3w["shift_lv_degree"] = shift_mv, shift_lv
        for fault in ("1ph", "2ph", "2ph-g"):
            with pytest.raises(perunit.NetworkError, match=rf"trafo3w\[0\].*{column}"):
                perunit.calc_sc(net, fault=fault)
        perunit.calc_sc(net)  # a three-phase fault has the same current in every line
    for group, shift_mv, shift_lv in (("YNyn6d5", 180.0, 150.0), ("Dyn11yn5", 330.0, 150.0), ("YN0yn0d11", 0.0, -30.0)):
        net = station("YNynd")
        net.trafo3w["vector_group"] = group
        net.trafo3w["shift_mv_degree"], net.trafo3w["shift_lv_degree"] = shift_mv, shift_lv
        perunit.calc_sc(net, fault="1ph")


def test_a_row_for_a_neutral_that_says_nothing_usable_is_named():
    def refused(match, group="YNynd", side="mv", **columns):
        net = station(group)
        neutral(net, side, rn_ohm=5.0, index=4)
        for column, value in columns.items():
            net.earthing[column] = value
        for fault in ("1ph", "2ph-g"):
            with pytest.raises(perunit.NetworkError, match=match):
                perunit.calc_sc(net, fault=fault)
        # these read no zero-sequence data and not this table
        perunit.calc_sc(net)
        perunit.calc_sc(net, fault="2ph")

    refused(r"earthing\[4\]\.side", side="lv")  # a delta has no neutral
    refused(r"earthing\[4\]\.side", side="lv", closed=False)
    refused(r"earthing\[4\]\.side", group="YNyd")  # an isolated star is not earthed by a row
    refused(r"earthing\[4\]\.side", side="tertiary")
    refused(r"earthing\[4\]\.side", side=None)
    refused(r"earthing\[4\]\.element", element=9)  # no such transformer
    refused(r"earthing\[4\]\.element", element=9, in_service=False)
    refused(r"earthing\[4\]\.x0_ohm", x0_ohm=0.5)  # the impedance of the winding is in vk0
    refused(r"earthing\[4\]\.r0_ohm", r0_ohm=0.5)
    refused(r"earthing\[4\]\.rn_ohm", rn_ohm=-1.0)
    refused(r"earthing\[4\]\.xn_ohm", xn_ohm=np.nan)
    # a second row for the same winding, while both are in service
    net = station("YNynd")
    neutral(net, "mv", rn_ohm=5.0, index=4)
    neutral(net, "mv", rn_ohm=6.0, index=5)
    with pytest.raises(perunit.NetworkError, match=r"earthing\[5\]\.side"):
        perunit.calc_sc(net, fault="1ph")
    net.earthing.loc[5, "in_service"] = False
    perunit.calc_sc(net, fault="1ph")
    # When a row is checked (ADR-0010, amendment 1): its element and its
    # side always, against the vector group only where the zero sequence of
    # the transformer is compiled. A row out of service, or one at a
    # transformer out of service, may name a delta.
    net = station("YNynd")
    neutral(net, "lv", rn_ohm=5.0, index=4)
    with pytest.raises(perunit.NetworkError, match=r"earthing\[4\]\.side names a winding"):
        perunit.calc_sc(net, fault="1ph")
    net.earthing.loc[4, "in_service"] = False
    perunit.calc_sc(net, fault="1ph")
    net.earthing.loc[4, "side"] = "tertiary"
    with pytest.raises(perunit.NetworkError, match=r"earthing\[4\]\.side has to be"):
        perunit.calc_sc(net, fault="1ph")
    net.earthing.loc[4, ["side", "in_service"]] = ["lv", True]
    net.trafo3w["in_service"] = False
    perunit.calc_sc(net, fault="1ph")
    assert net.res_bus_sc.ikss_ka.notna().all()
    # a side belongs to a three-winding transformer only
    net = station("YNynd")
    net["earthing"] = pd.DataFrame({"element_type": ["bus"], "element": [3], "side": ["mv"], "x0_ohm": [8.0]})
    with pytest.raises(perunit.NetworkError, match=r"earthing\[0\]\.side"):
        perunit.calc_sc(net, fault="1ph")


def test_a_zero_sequence_star_with_a_leg_of_no_impedance_names_its_columns():
    # Equal ratings and 8 + 12 = 20 percent, with the same R/X: the leg of
    # the high-voltage winding is (8 + 12 - 20) / 2. For the lowest currents
    # nothing is corrected, and it is exactly nothing.
    data = dict(
        sn_mv_mva=63.0, sn_lv_mva=63.0, vk0_hv_percent=8.0, vk0_mv_percent=20.0, vk0_lv_percent=12.0,
        vkr0_hv_percent=0.0, vkr0_mv_percent=0.0, vkr0_lv_percent=0.0,
    )  # fmt: skip
    net = station("YNynd", **data)
    for fault in ("1ph", "2ph-g"):
        with pytest.raises(perunit.NetworkError, match=r"trafo3w\[0\]\.vk0_hv_percent.*zero-sequence.*high-voltage winding"):
            perunit.calc_sc(net, fault=fault, case="min")
    # it is the zero sequence that is at fault: the other faults are calculated
    perunit.calc_sc(net, fault="2ph", case="min")
    perunit.calc_sc(net, case="min")
    assert net.res_bus_sc.ikss_ka.notna().all()
    # with K_T of each pair the three do not cancel
    perunit.calc_sc(net, fault="1ph", case="max")
    assert net.res_bus_sc.ikss_ka.notna().all()
    # an impedance at the neutral is in series with the leg: the branch has an impedance then
    neutral(net, "hv", rn_ohm=2.0)
    perunit.calc_sc(net, fault="1ph", case="min")
    assert net.res_bus_sc.ikss_ka.notna().all()
    # the leg of a winding that carries no zero-sequence current is not read
    net = station("Yynd", **data)
    perunit.calc_sc(net, fault="1ph", case="min")


def test_a_branch_that_closes_a_loop_of_phase_shifts_is_named_without_a_column():
    # An impedance element from the 20 kV to the 10 kV side of a transformer
    # whose delta turns by 150 degrees closes a loop around which the phase
    # shifts do not add up to zero: no unbalanced fault can be calculated.
    # The element has no column for a phase shift, and none is named; the
    # transformer, whose data are right, is not named either.
    line = dict(
        r_ohm_per_km=0.1, x_ohm_per_km=0.4, c_nf_per_km=0.0, max_i_ka=1.0, r0_ohm_per_km=0.4, x0_ohm_per_km=1.6,
        c0_nf_per_km=0.0, endtemp_degree=80.0,
    )  # fmt: skip
    net = terminals("YNynd")
    pp.create_impedance(
        net, 1, 2, rft_pu=0.02, xft_pu=0.1, sn_mva=40.0, rft0_pu=0.05, xft0_pu=0.3, rtf0_pu=0.05, xtf0_pu=0.3,
        gf0_pu=0.0, bf0_pu=0.0, gt0_pu=0.0, bt0_pu=0.0,
    )  # fmt: skip
    for fault in ("1ph", "2ph", "2ph-g"):
        with pytest.raises(perunit.NetworkError, match=r"^impedance\[0\] closes a loop .* add up to 150 degrees") as refusal:
            perunit.calc_sc(net, fault=fault)
        assert "shift_" not in str(refusal.value) and "trafo3w" not in str(refusal.value)
    perunit.calc_sc(net)  # a three-phase fault has the same current in every line
    assert net.res_bus_sc.ikss_ka.notna().all()
    # a line does the same
    net = terminals("YNynd")
    pp.create_line_from_parameters(net, 1, 2, 1.0, index=6, **line)
    for fault in ("1ph", "2ph", "2ph-g"):
        with pytest.raises(perunit.NetworkError, match=r"^line\[6\] closes a loop .* add up to 150 degrees") as refusal:
            perunit.calc_sc(net, fault=fault)
        assert "shift_" not in str(refusal.value)
    # between two windings that turn alike the loop adds up to zero
    net = terminals("YNynyn", levels=(110.0, 20.0, 20.0), vn_lv_kv=21.0)
    pp.create_line_from_parameters(net, 1, 2, 1.0, **line)
    for fault in ("1ph", "2ph", "2ph-g"):
        perunit.calc_sc(net, fault=fault)
        assert net.res_bus_sc.ikss_ka.notna().all()
    # A loop of transformers alone names a transformer and the column of
    # its phase shift: here the second of two side by side.
    net = terminals("YNynd")
    add_transformer(net, list(net.bus.index), "YNynd11", shift_lv_degree=330.0)
    with pytest.raises(perunit.NetworkError, match=r"^trafo3w\[1\]\.shift_lv_degree does not agree"):
        perunit.calc_sc(net, fault="1ph")


# --- impedance elements ---------------------------------------------------------


def with_impedances(alike=True):
    """`grid` of the other tests of unbalanced faults in miniature: a
    110 kV feeder, a transformer in Dyn, and at 20 kV an impedance element
    of 40 MVA, a line behind it and a second impedance element across both.
    The zero-sequence values differ in the two directions and have
    admittances to earth; the positive-sequence ones do if not `alike`."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 20.0, 20.0, 20.0)]
    pp.create_ext_grid(net, b[0], **FEEDERS[0])
    pp.create_transformer_from_parameters(
        net, b[0], b[1], sn_mva=25.0, vn_hv_kv=110.0, vn_lv_kv=20.0, vk_percent=12.0, vkr_percent=0.5, pfe_kw=0.0,
        i0_percent=0.0, shift_degree=150.0, vector_group="Dyn", vk0_percent=10.0, vkr0_percent=0.4,
        mag0_percent=100.0, mag0_rx=0.1, si0_hv_partial=0.3,
    )  # fmt: skip
    pp.create_impedance(
        net, b[1], b[2], rft_pu=0.02, xft_pu=0.1, sn_mva=40.0, rtf_pu=0.02 if alike else 0.03,
        xtf_pu=0.1 if alike else 0.12, rft0_pu=0.05, xft0_pu=0.3, rtf0_pu=0.07, xtf0_pu=0.35, gf0_pu=0.001,
        bf0_pu=0.002, gt0_pu=0.0005, bt0_pu=0.004,
    )  # fmt: skip
    pp.create_line_from_parameters(
        net, b[2], b[3], 5.0, r_ohm_per_km=0.1, x_ohm_per_km=0.4, c_nf_per_km=300.0, max_i_ka=1.0,
        r0_ohm_per_km=0.4, x0_ohm_per_km=1.6, c0_nf_per_km=150.0, endtemp_degree=80.0,
    )  # fmt: skip
    pp.create_impedance(
        net, b[3], b[1], rft_pu=0.01, xft_pu=0.06, sn_mva=10.0, rft0_pu=0.02, xft0_pu=0.2, rtf0_pu=0.015,
        xtf0_pu=0.15, gf0_pu=0.0, bf0_pu=0.001, gt0_pu=0.0, bt0_pu=0.0,
    )  # fmt: skip
    return net


@pytest.mark.parametrize("case", ["max", "min"])
@pytest.mark.parametrize("fault", ["1ph", "2ph"])
def test_impedance_elements_in_the_zero_sequence_are_pandapowers(case, fault):
    net = with_impedances()
    options = dict(fault=fault, case=case, ip=True, ith=True)
    ours = copy.deepcopy(net)
    perunit.calc_sc(ours, **options)
    assert_bus_results_equal(ours, pandapowers(net, **options), fault)
    factor = 3.0 if fault == "1ph" else np.sqrt(3.0)
    for bus in net.bus.index:
        options = dict(fault=fault, case=case, bus=int(bus), branch_results=True)
        ours, theirs = copy.deepcopy(net), pandapowers(net, **options)
        perunit.calc_sc(ours, **options)
        for table, ends in (("res_line_sc", ("from", "to")), ("res_trafo_sc", ("hv", "lv"))):
            for end in ends:
                x = factor * ours[table][f"ikss_1_{end}_ka"].to_numpy(dtype=float)
                y = theirs[table][f"ikss_{end}_ka"].to_numpy(dtype=float)
                assert np.allclose(x, y, rtol=1e-8, atol=1e-10), f"fault at bus {bus}: {table}, {end}"
    # with positive-sequence values that differ by direction the currents
    # are pandapower's too; its peak current is another (M2S, difference 5)
    net = with_impedances(alike=False)
    ours = copy.deepcopy(net)
    perunit.calc_sc(ours, fault=fault, case=case)
    assert_bus_results_equal(ours, pandapowers(net, fault=fault, case=case), fault)


def test_the_zero_sequence_of_an_impedance_element_is_its_own():
    net = with_impedances()
    perunit.calc_sc(net, fault="1ph")
    own = net.res_bus_sc.copy()
    # the zero-sequence values of the positive sequence give another result
    for name in ("rft", "xft", "rtf", "xtf"):
        net.impedance[f"{name}0_pu"] = net.impedance[f"{name}_pu"]
    perunit.calc_sc(net, fault="1ph")
    assert not np.allclose(own.ikss_ka[2:], net.res_bus_sc.ikss_ka[2:], rtol=1e-2)
    assert np.allclose(own.xk_ohm, net.res_bus_sc.xk_ohm, rtol=1e-12)
    # nothing is taken from the positive sequence in silence: every column is asked for
    for column in ("rft0_pu", "xft0_pu", "rtf0_pu", "xtf0_pu", "gf0_pu", "bf0_pu", "gt0_pu", "bt0_pu"):
        net = with_impedances()
        net.impedance.loc[1, column] = np.nan
        for fault in ("1ph", "2ph-g"):
            with pytest.raises(perunit.NetworkError, match=rf"impedance\[1\].*{column}"):
                perunit.calc_sc(net, fault=fault)
        net.impedance.drop(columns=[column], inplace=True)
        with pytest.raises(perunit.NetworkError, match=rf"impedance\[0\].*{column}"):
            perunit.calc_sc(net, fault="1ph")
        perunit.calc_sc(net, fault="2ph")  # reads no zero-sequence data
        perunit.calc_sc(net)


@pytest.mark.parametrize("to_earth", [dict(gt0_pu=0.05), dict(bt0_pu=-0.05), dict(bt0_pu=0.05), dict(gf0_pu=0.02, bt0_pu=-0.03)])
def test_zero_path_1_is_no_earthed_neutral_whatever_the_admittance_to_earth_is(to_earth):
    # A 20 kV network whose only connection to earth is the admittance of
    # an impedance element: a conductance, an inductive susceptance, a
    # capacitive one. No neutral is earthed, and `zero_path` is 1 for all
    # of them. The current by hand, in ohm: the element of 40 MVA has a base
    # of 20^2 / 40 = 10 ohm.
    admittances = dict(gf0_pu=0.0, bf0_pu=0.0, gt0_pu=0.0, bt0_pu=0.0)
    admittances.update(to_earth)
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, 20.0) for _ in range(2)]
    pp.create_ext_grid(net, b[0], s_sc_max_mva=500.0, rx_max=0.2, x0x_max=np.inf, r0x0_max=0.3)
    pp.create_impedance(
        net, b[0], b[1], rft_pu=0.02, xft_pu=0.1, sn_mva=40.0, rft0_pu=0.05, xft0_pu=0.3, rtf0_pu=0.05, xtf0_pu=0.3,
        **admittances,
    )  # fmt: skip
    perunit.calc_sc(net, fault="1ph")
    assert list(net.res_bus_sc.zero_path) == [1, 1]
    x1 = 1.1 * 20.0**2 / 500.0 / np.hypot(1.0, 0.2)
    z1 = complex(0.2 * x1, x1) + complex(0.02, 0.1) * 10.0
    series = complex(0.05, 0.3) * 10.0
    at_from = complex(admittances["gf0_pu"], admittances["bf0_pu"]) / 10.0
    at_to = complex(admittances["gt0_pu"], admittances["bt0_pu"]) / 10.0
    # from the to-side: its admittance beside the series impedance, behind which is that of the from-side
    behind = 1 / (series + 1 / at_from) if at_from else 0.0
    z0 = 1 / (at_to + behind)
    bus = net.res_bus_sc.loc[1]
    assert complex(bus.rk0_ohm, bus.xk0_ohm) == pytest.approx(z0, rel=1e-9)
    assert bus.ikss_ka == pytest.approx(np.sqrt(3.0) * 1.1 * 20.0 / abs(2 * z1 + z0), rel=1e-9)
    # without any admittance nothing returns
    for column in admittances:
        net.impedance[column] = 0.0
    perunit.calc_sc(net, fault="1ph")
    assert list(net.res_bus_sc.zero_path) == [0, 0] and (net.res_bus_sc.ikss_ka == 0.0).all()


# --- random networks ------------------------------------------------------------


def test_random_networks_with_three_windings_and_impedances_give_pandapowers_currents():
    from random_sequence_networks import random_net
    from test_calc_sc_unbalanced import difference

    faults, groups = set(), set()
    for seed in range(80):
        net, options = random_net(seed, ("three windings", "impedances"))
        size, where = difference(net, options)
        assert size < 1e-8, f"seed {seed} {options}: {where} differs by {size:.2e}"
        faults.add((options["fault"], options["case"]))
        groups.update(net.trafo3w.vector_group)
        assert len(net.impedance) >= 1
    assert len(faults) == 4 and len(groups) == 14
    # the rest of the network of a seed, and its options, are the same without them
    for seed in range(5):
        (net, options), (plain, same) = random_net(seed, ("three windings", "impedances")), random_net(seed)
        assert options == same and len(plain.trafo3w) == 0 and len(plain.impedance) == 0
        assert net.trafo.equals(plain.trafo) and net.switch.equals(plain.switch) and net.motor.equals(plain.motor)
        for column in ("from_bus", "to_bus", "length_km", "r0_ohm_per_km", "x0_ohm_per_km", "c0_nf_per_km"):
            assert (net.line[column].iloc[: len(plain.line)] == plain.line[column]).all()


def test_pandapowers_branch_currents_in_random_networks_with_three_windings():
    # as in the other tests of unbalanced faults: what pandapower writes per
    # end is the positive-sequence current times 3 or sqrt(3)
    from random_sequence_networks import random_net

    compared = {"res_line_sc": 0, "res_trafo_sc": 0, "res_trafo3w_sc": 0}
    failed = 0
    for seed in range(40):
        net, options = random_net(seed, ("three windings", "impedances"))
        options.update(ip=False, ith=False, branch_results=True)
        options["bus"] = int(np.random.default_rng(seed + 5).choice(net.bus.index))
        ours = copy.deepcopy(net)
        try:
            theirs = pandapowers(net, **options)
        except KeyError:  # pandapower 3.5.6 fails on some of these networks, for want of its own "ikss_ka"
            failed += 1
            continue
        perunit.calc_sc(ours, **options)
        factor = 3.0 if options["fault"] == "1ph" else np.sqrt(3.0)
        for table, ends in (("res_line_sc", ("from", "to")), ("res_trafo_sc", ("hv", "lv")), ("res_trafo3w_sc", SIDES)):
            for end in ends:
                x = factor * ours[table][f"ikss_1_{end}_ka"].to_numpy(dtype=float)
                y = theirs[table][f"ikss_{end}_ka"].to_numpy(dtype=float)
                both = ~np.isnan(x) & ~np.isnan(y)
                assert np.allclose(x[both], y[both], rtol=1e-8, atol=1e-10), f"seed {seed}: {table}, {end}"
                compared[table] += int(both.sum())
    assert compared["res_trafo3w_sc"] > 100 and compared["res_line_sc"] > 400 and failed < 10, (compared, failed)


def test_two_lines_and_earth_in_random_networks_with_three_windings():
    # pandapower has no such fault: the impedances it agrees on, and the
    # source voltage its line-to-line current gives, in the formulas of
    # symmetrical components
    from random_sequence_networks import random_net

    a = np.exp(2j * np.pi / 3)
    compared = 0
    for seed in range(30):
        net, options = random_net(seed, ("three windings", "impedances"))
        options.update(ip=False, ith=False)
        tables = {}
        for fault in ("1ph", "2ph", "2ph-g"):
            ours = copy.deepcopy(net)
            perunit.calc_sc(ours, **dict(options, fault=fault))
            tables[fault] = ours.res_bus_sc
        one, two, both = tables["1ph"], tables["2ph"], tables["2ph-g"]
        for bus in both.index[both.ikss_ka.notna()]:
            z1 = complex(one.rk_ohm[bus], one.xk_ohm[bus])
            e = two.ikss_ka[bus] * 2 * abs(z1) / np.sqrt(3.0)  # c Un / sqrt(3), in kV
            if np.isinf(one.xk0_ohm[bus]):
                assert both.ikss_ka[bus] == pytest.approx(two.ikss_ka[bus], rel=1e-12)
                continue
            z0 = complex(one.rk0_ohm[bus], one.xk0_ohm[bus])
            i1 = e / (z1 + z1 * z0 / (z1 + z0))
            i2, i0 = -i1 * z0 / (z1 + z0), -i1 * z1 / (z1 + z0)
            lines = np.abs([i0 + i1 + i2, i0 + a * a * i1 + a * i2, i0 + a * i1 + a * a * i2])
            found = both.loc[bus, ["ikss_a_ka", "ikss_b_ka", "ikss_c_ka"]].to_numpy(dtype=float)
            assert np.allclose(found, lines, rtol=1e-9, atol=1e-9 * lines.max()), f"seed {seed}, bus {bus}"
            assert both.ikss_e_ka[bus] == pytest.approx(3 * abs(i0), rel=1e-9)
            compared += 1
    assert compared > 200
