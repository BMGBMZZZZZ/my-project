"""Power station units in perunit.calc_sc: against pandapower where both
calculate the same thing, against arithmetic where they do not.

A generator that names a transformer in ``power_station_trafo`` forms a
power station unit with it. pandapower 3.5.6 has the factors of IEC 60909-0
for such units and the two kinds of network they need (one for a fault
outside the units, one for a fault at the bus of a unit's generator) for
three-phase and line-to-line faults; there perunit has to give its numbers
at every bus. Where perunit departs from it on purpose, the test says what
pandapower does, how large the difference is, and what perunit's number is
checked against (docs/reports/G.md lists them all).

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

SQRT3 = np.sqrt(3.0)
#: The buses of the generators of the two units of `station`.
GENERATOR_BUSES = (3, 4)


def station(direct_generator=True):
    """Two power station units at a meshed 110 kV network: unit A with an
    on-load tap changer, a neutral reactor at its transformer and its
    auxiliaries (bus 3; the generator is rated 21 kV at a 20 kV bus), unit B
    without a tap changer (bus 4). Beside them a network transformer to a
    20 kV line with a motor and a generator that is connected directly.

    The generator that is connected directly can be left out, for
    comparisons of line-to-earth faults: pandapower gives every generator
    an impedance to earth in the zero sequence (docs/reports/S.md; see
    `with_pandapowers_generator_impedance`), which shows at the 20 kV
    buses, where current returns through the neutral of the transformer.
    Those of the two units are behind deltas and show nowhere but at their
    own buses."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 110.0, 110.0, 20.0, 10.0, 20.0, 20.0, 6.0)]
    pp.create_ext_grid(
        net, b[0], s_sc_max_mva=6000.0, rx_max=0.1, s_sc_min_mva=2500.0, rx_min=0.15,
        x0x_max=3.0, r0x0_max=0.2, x0x_min=3.5, r0x0_min=0.25,
    )  # fmt: skip
    for start, end, km in ((0, 1, 15.0), (1, 2, 10.0), (0, 2, 22.0)):
        pp.create_line_from_parameters(
            net, b[start], b[end], km, r_ohm_per_km=0.12, x_ohm_per_km=0.39, c_nf_per_km=9.0, max_i_ka=0.6,
            r0_ohm_per_km=0.32, x0_ohm_per_km=1.26, c0_nf_per_km=5.0, endtemp_degree=80.0,
        )  # fmt: skip
    unit_a = pp.create_transformer_from_parameters(
        net, b[1], b[3], sn_mva=150.0, vn_hv_kv=115.0, vn_lv_kv=21.0, vk_percent=16.0, vkr_percent=0.5, pfe_kw=0.0,
        i0_percent=0.0, shift_degree=150.0, vector_group="YNd", vk0_percent=15.2, vkr0_percent=0.5, mag0_percent=100.0,
        mag0_rx=0.0, si0_hv_partial=0.5, xn_ohm=22.0, power_station_unit=True, oltc=True,
    )  # fmt: skip
    pp.create_gen(
        net, b[3], 120.0, vn_kv=21.0, sn_mva=150.0, xdss_pu=0.14, rdss_ohm=0.002, cos_phi=0.85, pg_percent=0.0,
        power_station_trafo=unit_a,
    )  # fmt: skip
    unit_b = pp.create_transformer_from_parameters(
        net, b[2], b[4], sn_mva=100.0, vn_hv_kv=120.0, vn_lv_kv=10.5, vk_percent=12.0, vkr_percent=0.5, pfe_kw=0.0,
        i0_percent=0.0, shift_degree=150.0, vector_group="Yd", vk0_percent=12.0, vkr0_percent=0.5, mag0_percent=100.0,
        mag0_rx=0.0, si0_hv_partial=0.5, power_station_unit=True, oltc=False, pt_percent=2.5,
    )  # fmt: skip
    pp.create_gen(
        net, b[4], 80.0, vn_kv=10.5, sn_mva=100.0, xdss_pu=0.16, rdss_ohm=0.005, cos_phi=0.9, pg_percent=7.5,
        power_station_trafo=unit_b,
    )  # fmt: skip
    # the auxiliaries of unit A: a transformer at the generator's bus, a motor behind it
    pp.create_transformer_from_parameters(
        net, b[3], b[7], sn_mva=16.0, vn_hv_kv=21.0, vn_lv_kv=6.3, vk_percent=8.0, vkr_percent=0.8, pfe_kw=0.0,
        i0_percent=0.0, shift_degree=150.0, vector_group="Dyn", vk0_percent=7.5, vkr0_percent=0.8, mag0_percent=100.0,
        mag0_rx=0.0, si0_hv_partial=0.5,
    )  # fmt: skip
    pp.create_motor(net, b[7], pn_mech_mw=4.0, cos_phi=0.9, cos_phi_n=0.88, efficiency_n_percent=96.0, lrc_pu=5.5, rx=0.15, vn_kv=6.0)
    # a network transformer, a line, a motor and a generator without a unit transformer
    pp.create_transformer_from_parameters(
        net, b[1], b[5], sn_mva=40.0, vn_hv_kv=110.0, vn_lv_kv=20.0, vk_percent=12.0, vkr_percent=0.4, pfe_kw=0.0,
        i0_percent=0.0, shift_degree=150.0, vector_group="Dyn", vk0_percent=11.0, vkr0_percent=0.4, mag0_percent=100.0,
        mag0_rx=0.0, si0_hv_partial=0.5, rn_ohm=4.0,
    )  # fmt: skip
    pp.create_line_from_parameters(
        net, b[5], b[6], 4.0, r_ohm_per_km=0.125, x_ohm_per_km=0.11, c_nf_per_km=250.0, max_i_ka=0.4,
        r0_ohm_per_km=0.5, x0_ohm_per_km=0.44, c0_nf_per_km=250.0, endtemp_degree=160.0,
    )  # fmt: skip
    pp.create_motor(net, b[5], pn_mech_mw=2.0, cos_phi=0.9, cos_phi_n=0.87, efficiency_n_percent=95.0, lrc_pu=6.0, rx=0.2, vn_kv=20.0)
    if direct_generator:
        pp.create_gen(net, b[6], 10.0, vn_kv=21.0, sn_mva=20.0, xdss_pu=0.18, rdss_ohm=0.05, cos_phi=0.8, pg_percent=5.0)
    return net


def difference(net, options, skip=()):
    """The largest relative difference between perunit's and pandapower's
    ``res_bus_sc`` over the columns pandapower has, the buses in ``skip``
    left out, and where it is. pandapower's thermal currents are put right
    first where perunit differs from them on purpose (thermal_current.py)."""
    ours, theirs = copy.deepcopy(net), copy.deepcopy(net)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sc.calc_sc(theirs, **options)
        put_right(theirs, net, **options)
        perunit.calc_sc(ours, **options)
    a, b = ours.res_bus_sc, theirs.res_bus_sc
    assert list(a.columns[: len(b.columns)]) == list(b.columns) and list(a.index) == list(b.index)
    assert len(b) > 0
    keep = np.array([label not in skip for label in b.index])
    worst = (0.0, None)
    pairs = [("rk_ohm", "xk_ohm")] + ([("rk0_ohm", "xk0_ohm")] if "rk0_ohm" in b else [])
    values = {}
    for r, x in pairs:  # impedances as complex numbers: a small part beside a large one is no finding
        values[r] = tuple(np.array([complex(*z) for z in zip(t[r], t[x])]) for t in (a, b))
    for column in b.columns:
        if options.get("fault") == "1ph" and column in ("ip_ka", "ith_ka"):
            continue  # pandapower leaves them out
        if column not in [name for pair in pairs for name in pair]:
            values[column] = (a[column].to_numpy(dtype=float), b[column].to_numpy(dtype=float))
    for column, (x, y) in values.items():
        # infinite in both where zero-sequence current has no way back; NaN in both where no bus is
        same = (np.isinf(x) & np.isinf(y)) | (np.isnan(x) & np.isnan(y))
        with np.errstate(invalid="ignore"):
            d = np.where(same | ~keep, 0.0, np.abs(x - y) / np.maximum(np.abs(y), 1e-6))
        d = np.where(np.isnan(d), np.inf, d)
        if d.max(initial=0.0) > worst[0]:
            worst = (float(d.max()), f"{column} at bus {a.index[int(d.argmax())]}")
    return worst


def with_pandapowers_generator_impedance(net):
    """`net` with what pandapower 3.5.6 puts between the bus of a
    generator in service and earth in the zero sequence, as rows of
    `net.earthing`: 1000 (1 + j) per unit on 1 MVA and the nominal voltage
    of the bus, which is Un^2 * 1000 (1 + j) ohm with Un in kV: 100 kilohm
    (1 + j) at 10 kV, 400 kilohm (1 + j) at 20 kV. In perunit a third of it
    at the neutral is the same thing. Where a feeder is at the generator's
    bus pandapower has none.

    With these rows perunit's line-to-earth currents are pandapower's also
    where a generator's bus has a way back for zero-sequence current; a
    test below holds that, and it is how the impedance is known."""
    feeders = set(net.ext_grid.bus[net.ext_grid.in_service])
    generators = [int(g) for g in net.gen.index if net.gen.in_service[g] and net.gen.bus[g] not in feeders]
    at_neutral = [1000.0 * float(net.bus.vn_kv[net.gen.bus[g]]) ** 2 / 3.0 for g in generators]
    net["earthing"] = pd.DataFrame({"element_type": "gen", "element": generators, "rn_ohm": at_neutral, "xn_ohm": at_neutral})
    return net


OPTIONS = [
    {},
    {"ip": True, "ith": True},
    {"ip": True, "topology": "radial"},
    {"ip": True, "ith": True, "kappa_method": "B", "topology": "meshed"},
    {"r_fault_ohm": 0.1, "x_fault_ohm": 0.2, "ip": True, "ith": True, "tk_s": 0.3},
    {"bus": [1, 3, 7], "ip": True},
    {"bus": 4, "ip": True, "ith": True},
    {"lv_tol_percent": 6, "ip": True},
]


# --- where pandapower calculates the same ---------------------------------------


@pytest.mark.parametrize("case", ["max", "min"])
@pytest.mark.parametrize("fault", ["3ph", "2ph"])
@pytest.mark.parametrize("options", OPTIONS)
def test_three_phase_and_line_to_line_faults_are_pandapowers_at_every_bus(fault, case, options):
    # every bus: those of the two generators, the auxiliaries of unit A, the rest
    size, where = difference(station(), dict(options, fault=fault, case=case))
    assert size < 1e-9, f"{where} differs by {size:.2e}"


@pytest.mark.parametrize("case", ["max", "min"])
@pytest.mark.parametrize("options", OPTIONS[:6])
def test_line_to_earth_faults_are_pandapowers_outside_the_generators_buses(case, options):
    # The zero-sequence impedance of a unit transformer has the factor of
    # its unit, what is at its neutral has none. At the buses of the
    # generators perunit differs on purpose: see below.
    size, where = difference(station(direct_generator=False), dict(options, fault="1ph", case=case), skip=GENERATOR_BUSES)
    assert size < 1e-9, f"{where} differs by {size:.2e}"


@pytest.mark.parametrize("case", ["max", "min"])
def test_pandapowers_impedance_at_a_generator_in_the_zero_sequence(case):
    # With the generator that is connected directly, at the 20 kV line
    # whose transformer has an earthed star: perunit, where a generator's
    # neutral is isolated, differs from pandapower by 2.5e-5 in the
    # zero-sequence impedance at that generator's bus. Given pandapower's
    # impedance at every generator as rows of net.earthing, it does not.
    options = dict(fault="1ph", case=case)
    size, where = difference(station(), options, skip=GENERATOR_BUSES)
    assert 1e-5 < size < 5e-5 and where == "rk0_ohm at bus 6", f"{where} differs by {size:.2e}"
    size, where = difference(with_pandapowers_generator_impedance(station()), options, skip=GENERATOR_BUSES)
    assert size < 1e-9, f"{where} differs by {size:.2e}"
    # With a feeder at that generator's bus pandapower has no such
    # impedance there: the two agree without a row for it.
    net = station()
    pp.create_ext_grid(
        net, 6, s_sc_max_mva=200.0, rx_max=0.1, s_sc_min_mva=150.0, rx_min=0.1, x0x_max=5.0, r0x0_max=0.1, x0x_min=5.0, r0x0_min=0.1
    )  # fmt: skip
    net = with_pandapowers_generator_impedance(net)
    assert list(net.earthing.element) == [0, 1]
    size, where = difference(net, options, skip=GENERATOR_BUSES)
    assert size < 1e-9, f"{where} differs by {size:.2e}"


def test_the_factors_apply_as_pandapower_has_them_in_every_arrangement():
    # with and without a tap changer, the generator's and the transformer's
    # rated voltages on and off the nominal ones, p_G and p_T, the generator
    # or the transformer out of service, a transformer that is marked while
    # no generator names it
    def changed(values, direct_generator=True):
        net = station(direct_generator)
        for (table, column), value in values.items():
            net[table].loc[0, column] = value
        return net

    arrangements = [
        {("trafo", "oltc"): False},
        {("trafo", "oltc"): False, ("gen", "pg_percent"): 6.0, ("trafo", "pt_percent"): -4.0},
        {("trafo", "pt_percent"): 8.0},  # not read with a tap changer
        {("gen", "vn_kv"): 20.0, ("trafo", "vn_lv_kv"): 20.0},
        {("gen", "vn_kv"): 19.0, ("trafo", "vn_hv_kv"): 121.0},
        {("gen", "in_service"): False},
        {("gen", "power_station_trafo"): np.nan},
        {("gen", "cos_phi"): 1.0, ("gen", "xdss_pu"): 0.3},
    ]
    for number, values in enumerate(arrangements):
        for fault in ("3ph", "2ph", "1ph"):
            for case in ("max", "min"):
                net = changed(values, direct_generator=fault != "1ph")
                skip = GENERATOR_BUSES if fault == "1ph" else ()
                size, where = difference(net, dict(fault=fault, case=case, ip=True, ith=True), skip=skip)
                assert size < 1e-9, f"arrangement {number}, {fault}, {case}: {where} differs by {size:.2e}"
    # The unit transformer out of service: pandapower answers for the buses
    # outside (the generator keeps the factor of its unit) and fails at the
    # generator's bus.
    net = changed({("trafo", "in_service"): False})
    outside = [0, 1, 2, 4, 5, 6]
    size, where = difference(net, dict(bus=outside, ip=True))
    assert size < 1e-9, f"{where} differs by {size:.2e}"
    with pytest.raises(IndexError), warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sc.calc_sc(copy.deepcopy(net), bus=3)
    # perunit calculates it: the generator alone with K_G,S, at its rated
    # voltage, beside its auxiliaries
    perunit.calc_sc(net, bus=3)
    sin_phi = np.sqrt(1.0 - 0.85**2)
    k_gs = 1.1 / (1.0 + 0.14 * sin_phi)
    generator = 1.1 * 21.0 / SQRT3 / abs(k_gs * complex(0.002, 0.14 * 21.0**2 / 150.0))
    assert generator < net.res_bus_sc.ikss_ka[3] < generator * 1.05


def test_a_fault_in_the_auxiliaries_of_a_unit_sees_the_network_for_faults_outside():
    # as in pandapower: the bus behind the auxiliary transformer is no bus
    # of a generator, so the unit has K_S there
    net = station()
    size, where = difference(net, dict(bus=7, ip=True, ith=True))
    assert size < 1e-9, f"{where} differs by {size:.2e}"


BRANCH_TABLES = ("res_line_sc", "res_trafo_sc", "res_trafo3w_sc")


def branch_difference(net, options):
    """None if perunit's tables of a three-phase fault equal pandapower's,
    else what differs. pandapower's thermal currents are put right first
    where perunit differs from them on purpose (thermal_current.py)."""
    ours, theirs = copy.deepcopy(net), copy.deepcopy(net)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            sc.calc_sc(theirs, **options)
        except Exception as error:  # pandapower's branch results fail on some networks
            return f"pandapower fails: {type(error).__name__}"
        put_right(theirs, net, **options)
        perunit.calc_sc(ours, **options)
    for table in ("res_bus_sc", *BRANCH_TABLES):
        b = theirs[table]
        if len(b) == 0:
            continue  # pandapower's empty tables have no columns
        a = ours[table]
        if list(a.columns) != list(b.columns) or list(a.index) != list(b.index):
            return f"{table}: other columns or rows"
        b = b.where(~(b.abs() >= 1e9), 0.0)  # pandapower writes 1e10 for the lowest of no current
        for column in b.columns:
            x, y = a[column].to_numpy(dtype=float), b[column].to_numpy(dtype=float)
            if "degree" in column:
                # the angle of nothing is anything, and 180 is -180
                size = column.replace("_degree", "_ka") if "ikss" in column else column.replace("va_", "vm_").replace("_degree", "_pu")
                turn = np.abs(np.angle(np.exp(1j * np.deg2rad(x - y))))
                turn[(np.isnan(x) & np.isnan(y)) | (np.nan_to_num(b[size].to_numpy(dtype=float)) < 1e-9)] = 0.0
                if np.isnan(turn).any() or turn.max(initial=0.0) > 1e-7:
                    return f"{table}.{column}: angles differ"
                continue
            if not np.array_equal(np.isnan(x), np.isnan(y)):
                return f"{table}.{column}: NaN in other rows"
            if np.isfinite(y).any() and np.nanmax(np.abs(x - y) / np.maximum(np.abs(y), 1.0)) > 1e-8:
                return f"{table}.{column}: {x} against {y}"
    return None


@pytest.mark.parametrize("case", ["max", "min"])
@pytest.mark.parametrize("bus", [0, 1, 2, 5, 6, 7])
def test_the_branches_during_a_fault_outside_the_units_are_pandapowers(case, bus):
    assert branch_difference(station(), dict(bus=bus, case=case, branch_results=True, ip=True, ith=True)) is None


def test_the_branches_during_a_fault_at_a_generators_bus():
    # pandapower fails for the bus alone, and with a second bus gives the
    # currents per fault only on request. Unit B, its generator and the
    # low-voltage winding of its transformer rated at the nominal voltage
    # of the bus: there the two agree.
    net = station()
    net.gen.loc[1, "vn_kv"] = 10.0
    net.trafo.loc[1, "vn_lv_kv"] = 10.0
    with pytest.raises(ValueError), warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sc.calc_sc(copy.deepcopy(net), bus=4, branch_results=True)
    ours, theirs = copy.deepcopy(net), copy.deepcopy(net)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sc.calc_sc(theirs, bus=[2, 4], branch_results=True, return_all_currents=True)
    perunit.calc_sc(ours, bus=4, branch_results=True)
    for table, columns in (("res_line_sc", ["ikss_ka"]), ("res_trafo_sc", ["ikss_hv_ka", "ikss_lv_ka"])):
        at_generator = theirs[table].xs(4, level=1)
        for column in columns:
            assert ours[table][column].to_numpy() == pytest.approx(at_generator[column].to_numpy(), rel=1e-9, abs=1e-12), column
    # what the unit transformer carries is what the fault has less the generator's own current
    assert ours.res_trafo_sc.ikss_lv_ka[1] < ours.res_bus_sc.ikss_ka[4]


def test_random_networks_with_units_give_pandapowers_three_phase_currents():
    from random_sc_networks import random_net
    from random_sequence_networks import unit_generator_buses

    at_generators = 0
    for seed in range(60):
        net, options = random_net(seed, ("power station units",))
        ours, theirs = copy.deepcopy(net), copy.deepcopy(net)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            sc.calc_sc(theirs, **options)
            put_right(theirs, net, **options)  # the thermal currents, where perunit differs on purpose
            perunit.calc_sc(ours, **options)
        a, b = ours.res_bus_sc, theirs.res_bus_sc
        assert list(a.columns) == list(b.columns) and list(a.index) == list(b.index)
        generators = [bus for bus in unit_generator_buses(net) if bus in a.index]
        at_generators += len(generators)
        for column in b.columns:
            x, y = a[column].to_numpy(dtype=float), b[column].to_numpy(dtype=float)
            assert np.array_equal(np.isnan(x), np.isnan(y)), f"seed {seed}, {column}"
            d = np.abs(x - y) / np.maximum(np.abs(y), 1.0)
            if column == "skss_mw":
                # At the bus of a unit's generator pandapower's power is not
                # sqrt(3) Un I"k where a converter feeds the fault: see
                # test_the_power_at_a_generators_bus_is_that_of_the_current.
                d[[a.index.get_loc(bus) for bus in generators]] = 0.0
                assert np.allclose(x, SQRT3 * net.bus.vn_kv[a.index].to_numpy() * a.ikss_ka.to_numpy(), rtol=1e-12, equal_nan=True)
            assert np.nanmax(d, initial=0.0) < 1e-9, f"seed {seed} {options}: {column} differs by {np.nanmax(d):.2e}"
    assert at_generators > 40


def test_random_networks_with_units_give_pandapowers_branch_results():
    from random_sc_networks import random_net
    from random_sequence_networks import unit_generator_buses

    compared = 0
    for seed in range(40):
        net, options = random_net(seed, ("power station units",))
        outside = [int(bus) for bus in net.bus.index if bus not in unit_generator_buses(net)]
        fault_at = int(np.random.default_rng(seed + 10**6).choice(outside))
        found = branch_difference(net, dict(options, bus=fault_at, branch_results=True))
        if found is not None and found.startswith("pandapower fails"):
            continue
        assert found is None, f"seed {seed}: {found}"
        compared += 1
    assert compared >= 25


def test_random_networks_with_units_give_pandapowers_unbalanced_currents():
    from random_sequence_networks import random_net, unit_generator_buses

    compared = set()
    for seed in range(60):
        net, options = random_net(seed, ("power station units",))
        # line to earth: not at the buses of the generators, where perunit differs on purpose
        skip = unit_generator_buses(net) if options["fault"] == "1ph" else ()
        size, where = difference(net, options, skip=skip)
        assert size < 1e-8, f"seed {seed} {options}: {where} differs by {size:.2e}"
        compared.add((options["fault"], options["case"]))
    assert len(compared) == 4


def test_every_fault_is_calculated_on_its_own():
    # the rows of one run are those of a run per bus, whichever network a bus needs
    net = station()
    for fault in ("3ph", "1ph", "2ph", "2ph-g"):
        options = dict(fault=fault, ip=True, ith=True)
        perunit.calc_sc(net, **options)
        together = net.res_bus_sc.copy()
        for bus in net.bus.index:
            perunit.calc_sc(net, bus=bus, **options)
            assert list(net.res_bus_sc.index) == [bus]
            np.testing.assert_allclose(net.res_bus_sc.loc[bus].to_numpy(), together.loc[bus].to_numpy(), rtol=1e-12, atol=1e-15)
        perunit.calc_sc(net, bus=[7, 3, 0, 4], **options)
        assert list(net.res_bus_sc.index) == [7, 3, 0, 4]
        np.testing.assert_allclose(net.res_bus_sc.to_numpy(), together.loc[[7, 3, 0, 4]].to_numpy(), rtol=1e-12, atol=1e-15)


def test_the_columns_of_a_unit_transformer_change_nothing_without_units():
    # oltc and pt_percent say something about a unit transformer only:
    # whatever flags and numbers they hold, a network without units is
    # calculated as before
    net = station()
    net.gen["power_station_trafo"] = np.nan
    net.trafo["power_station_unit"] = False
    perunit.calc_sc(net, ip=True, ith=True)
    before = net.res_bus_sc.copy()
    net.trafo["oltc"] = [False, True, True, False]
    net.trafo["pt_percent"] = [5.0, -3.0, np.inf, 250.0]
    perunit.calc_sc(net, ip=True, ith=True)
    pd.testing.assert_frame_equal(net.res_bus_sc, before, check_exact=True)
    size, where = difference(net, dict(ip=True, ith=True))
    assert size < 1e-9, f"{where} differs by {size:.2e}"


def test_the_columns_of_a_unit_transformer_are_read_in_every_calculation():
    # Since units are calculated, trafo.oltc and trafo.pt_percent are
    # columns of the network as perunit reads it. Like every such column
    # they are read in every calculation, a power flow included and with or
    # without units, and what is no flag or no number there is refused by
    # name. pandapower looks at them only where it calculates a unit, and
    # there takes any text in oltc for True.
    def without_units():
        net = station()
        net.gen["power_station_trafo"] = np.nan
        net.trafo["power_station_unit"] = False
        return net

    for calculate in (perunit.runpp, perunit.calc_sc):
        calculate(without_units())
        for column, value, message in (
            ("oltc", "yes", r"trafo\[0\]\.oltc is 'yes'; the column holds True or False"),
            ("pt_percent", "2.5", r"trafo\[0\]\.pt_percent is '2.5', not a number"),
        ):
            net = without_units()
            net.trafo[column] = net.trafo[column].astype(object)
            net.trafo.loc[0, column] = value
            with pytest.raises(perunit.NetworkError, match=message):
                calculate(net)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                (pp.runpp if calculate is perunit.runpp else sc.calc_sc)(net)
        # The row is named by its label: with the four transformers
        # labelled 4, 8, 6 and 2 and the text in the third, it is trafo[6],
        # neither the first row nor position 2.
        for column, value, message in (
            ("oltc", "yes", r"trafo\[6\]\.oltc is 'yes'; the column holds True or False"),
            ("pt_percent", "2.5", r"trafo\[6\]\.pt_percent is '2.5', not a number"),
        ):
            net = without_units()
            net.trafo.index = [4, 8, 6, 2]
            net.trafo[column] = net.trafo[column].astype(object)
            net.trafo.loc[6, column] = value
            with pytest.raises(perunit.NetworkError, match=message):
                calculate(net)


def test_the_factors_have_the_voltage_factor_of_the_generators_bus():
    # A unit whose generator is at 0.69 kV: c_max in K_S, K_SO, K_G,S and
    # K_G,SO is that of the generator's bus, 1.05 at low voltage with a
    # tolerance of 6 %, not the 1.1 of the 110 kV bus behind the
    # transformer. The same by hand: tests/power_station_units.rs.
    for oltc in (True, False):
        net = one_unit(bus_kv=0.69, vn_lv_kv=0.69, sn_mva=3.0, oltc=oltc)
        net.gen.loc[0, ["vn_kv", "sn_mva", "rdss_ohm", "p_mw"]] = [0.69, 3.0, 1e-4, 2.0]
        for tolerance in (6, 10):
            for fault in ("3ph", "2ph"):
                for case in ("max", "min"):
                    options = dict(fault=fault, case=case, lv_tol_percent=tolerance, ip=True, ith=True)
                    size, where = difference(net, options)
                    assert size < 1e-9, f"oltc {oltc}, {options}: {where} differs by {size:.2e}"
        # At the 110 kV bus the tolerance shows in nothing but the factor:
        # with 1.05 in it the unit's impedance is smaller than with 1.1.
        assert currents(net, lv_tol_percent=6)[1] / currents(net, lv_tol_percent=10)[1] - 1 > 1e-4


def beside_the_generator(group, hv_kv, lv_kv, xn_ohm=0.0):
    """`one_unit` with its transformer in `group`, rated `hv_kv` / `lv_kv`,
    with `xn_ohm` at its neutral, and 2 km of 20 kV line from the
    generator's bus to a bus 3: a bus at the low-voltage side of the unit
    that is no generator's bus."""
    net = one_unit(
        vector_group=group, shift_degree=150.0 if group in ("YNd", "Yd", "Dyn", "Dy", "ZNyn") else 0.0, xn_ohm=xn_ohm, mag0_percent=60.0,
        mag0_rx=0.1, si0_hv_partial=0.3, vn_hv_kv=hv_kv, vn_lv_kv=lv_kv,
    )  # fmt: skip
    pp.create_line_from_parameters(
        net, 2, pp.create_bus(net, 20.0), 2.0, r_ohm_per_km=0.1, x_ohm_per_km=0.3, c_nf_per_km=0.0, max_i_ka=1.0,
        r0_ohm_per_km=0.4, x0_ohm_per_km=1.2, c0_nf_per_km=0.0, endtemp_degree=80.0,
    )  # fmt: skip
    return net


@pytest.mark.parametrize("case", ["max", "min"])
@pytest.mark.parametrize("group", ["YNd", "Yd", "YNy", "Dyn", "Yyn", "YNyn", "Dd", "Yy", "Dy", "ZNd", "ZNyn"])
def test_line_to_earth_faults_with_the_unit_transformer_in_every_vector_group(group, case):
    # What of the zero sequence of a unit transformer is the same as
    # pandapower's, at every bus but that of the unit's generator (bus 2,
    # where perunit takes the network of that bus). Bus 3 is beside the
    # generator's bus, at the low-voltage side of the unit. pandapower's
    # impedance at the generator is given to perunit, so that the two can
    # be compared to rounding there too.
    #
    # Without an earthed star at the low-voltage side (YNd, Yd, YNy, Dd,
    # Yy, Dy, ZNd): whatever the rated voltages of the transformer are.
    # With one (Dyn, Yyn, YNyn, ZNyn): where the rated voltages are the
    # nominal ones of its buses and nothing is at its neutral. Otherwise
    # perunit differs on purpose, by more than 1e-3 (ZNyn: 8e-4 to 1e-2 in
    # the zero-sequence resistance at bus 3):
    # test_the_zero_sequence_of_a_unit_transformer_is_at_the_winding_it_belongs_to,
    # which has the hand calculations for Dyn, Yyn and YNyn; ZNyn is
    # measured here and no more.
    options = dict(fault="1ph", case=case)
    star_at_the_low_voltage_side = group in ("Dyn", "Yyn", "YNyn", "ZNyn")
    for hv_kv, lv_kv in ((110.0, 20.0), (115.0, 21.0), (115.0, 20.0), (110.0, 21.0)):
        nominal = (hv_kv, lv_kv) == (110.0, 20.0)
        net = with_pandapowers_generator_impedance(beside_the_generator(group, hv_kv, lv_kv))
        size, where = difference(net, options, skip=(2,))
        if star_at_the_low_voltage_side and not nominal:
            assert size > (5e-4 if group == "ZNyn" else 1e-3), f"{hv_kv}/{lv_kv}: {where} differs by {size:.2e} only"
            assert group != "ZNyn" or (size < 2e-2 and where == "rk0_ohm at bus 3"), f"{hv_kv}/{lv_kv}: {where} differs by {size:.2e}"
        else:
            assert size < 1e-9, f"{hv_kv}/{lv_kv}: {where} differs by {size:.2e}"
        # The same transformer without the mark, a network transformer
        # beside a generator: the two agree at every bus and with every
        # rated voltage, in every group but those with a zigzag. An earthed
        # zigzag at the high-voltage side perunit refers with the ratio of
        # that side and pandapower, without the mark, with the other
        # side's: a difference of docs/reports/S.md, up to 8.4 % of the
        # zero-sequence resistance at the high-voltage bus here. With the
        # mark the two agree (above).
        net.gen["power_station_trafo"] = np.nan
        net.trafo["power_station_unit"] = False
        size, where = difference(net, options)
        if group in ("ZNd", "ZNyn") and not nominal:
            assert 5e-3 < size < 9e-2 and where == "rk0_ohm at bus 1", f"{hv_kv}/{lv_kv} without the mark: {where} differs by {size:.2e}"
        else:
            assert size < 1e-9, f"{hv_kv}/{lv_kv} without the mark: {where} differs by {size:.2e}"
    if star_at_the_low_voltage_side:
        assert currents(beside_the_generator(group, 110.0, 20.0), **options)[3] > 6.0  # a current, not a zero


@pytest.mark.parametrize("what", ["feeder", "motor"])
def test_a_feeder_or_a_motor_at_the_bus_of_a_units_generator_is_pandapowers(what):
    # At the bus of a unit's generator one voltage drives the fault,
    # c U_rG / sqrt(3), and a feeder or a motor there has the impedance it
    # has anywhere. pandapower does the same, so the initial current, the
    # power and the impedance are its numbers. The peak and the thermal
    # current by method C are not, as at the bus of any generator
    # (difference 2 of docs/reports/M2S.md): the same size with the
    # generator as one that is no unit.
    sizes = {}
    for unit in (True, False):
        net = one_unit()
        if what == "feeder":
            pp.create_ext_grid(net, 2, s_sc_max_mva=500.0, rx_max=0.1, s_sc_min_mva=300.0, rx_min=0.1)
        else:
            pp.create_motor(net, 2, pn_mech_mw=10.0, cos_phi=0.9, cos_phi_n=0.88, efficiency_n_percent=96.0, lrc_pu=5.5, rx=0.15, vn_kv=20.0)
        if not unit:
            net.gen["power_station_trafo"] = np.nan
            net.trafo["power_station_unit"] = False
        for fault in ("3ph", "2ph"):
            for case in ("max", "min"):
                size, where = difference(net, dict(fault=fault, case=case, ip=True, kappa_method="B", topology="meshed"))
                assert size < 1e-9, f"unit {unit}, {fault}, {case}: {where} differs by {size:.2e}"
        ours, theirs = copy.deepcopy(net), copy.deepcopy(net)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            sc.calc_sc(theirs, ip=True, ith=True)
        perunit.calc_sc(ours, ip=True, ith=True)
        assert ours.res_bus_sc.ikss_ka.to_numpy() == pytest.approx(theirs.res_bus_sc.ikss_ka.to_numpy(), rel=1e-12)
        sizes[unit] = [ours.res_bus_sc[column][2] / theirs.res_bus_sc[column][2] - 1 for column in ("ip_ka", "ith_ka")]
    expected = {"feeder": (-0.0109, -0.0029), "motor": (-0.0044, -0.0012)}[what]
    assert sizes[True] == pytest.approx(expected, abs=1e-4)
    assert sizes[False] == pytest.approx(sizes[True], abs=5e-4)
    # What is open against the standard (docs/reports/G.md). The feeder's
    # impedance is made for c Un, Z_Q = c Un^2 / S"k, so that it feeds
    # S"k / (sqrt(3) Un) = 14.434 kA into a fault at its own bus; the
    # motor, rated at Un, feeds c Un / (sqrt(3) Z_M) = 2.067 kA. Under
    # c U_rG each feeds U_rG / Un = 1.05 times that. By hand, the three
    # sources at the bus one by one:
    x_q = 1.1 * 110.0**2 / 4000.0 / np.hypot(1.0, 0.1)
    grid = complex(0.1 * x_q, x_q) + 12.0 * complex(0.1, 0.4)
    x_t = np.sqrt(0.16**2 - 0.005**2)
    behind = (complex(0.005, x_t) * 115.0**2 / 150.0 + grid) / (115.0 / 21.0) ** 2
    k_gs = 1.1 / (1.0 + 0.14 * np.sqrt(1.0 - 0.85**2))
    if what == "feeder":
        x_f = 1.1 * 20.0**2 / 500.0 / np.hypot(1.0, 0.1)
        third, its_own = complex(0.1 * x_f, x_f), 500.0 / (SQRT3 * 20.0)
        pinned, more = 64.656495, 0.0113
    else:
        z_m = 20.0**2 / (5.5 * 10.0 / (0.88 * 0.96))
        third, its_own = complex(0.15, 1.0) * z_m / np.hypot(1.0, 0.15), 1.1 * 20.0 / (SQRT3 * z_m)
        pinned, more = 51.682468, 0.0020
    source = 1.1 * 21.0 / SQRT3
    parts = [source / (k_gs * complex(0.002, 0.14 * 21.0**2 / 150.0)), source / behind, source / third]
    net.gen["power_station_trafo"] = 0
    net.trafo["power_station_unit"] = True
    ikss = currents(net)[2]
    assert ikss == pytest.approx(abs(sum(parts)), rel=1e-12)
    assert ikss == pytest.approx(pinned, abs=1e-6)
    assert abs(parts[2]) == pytest.approx(1.05 * its_own, rel=1e-12)
    # with the feeder's own 14.434 kA in place of the 15.155 kA: 1.1 %
    # less; with the motor's own 2.067 kA in place of 2.170 kA: 0.2 % less
    own = abs(parts[0] + parts[1] + parts[2] / 1.05)
    assert ikss / own - 1 == pytest.approx(more, abs=1e-4)


# --- where perunit differs from pandapower on purpose -----------------------------


def one_unit(bus_kv=20.0, **trafo):
    """A feeder, 12 km of 110 kV line and one unit: a transformer of
    150 MVA, 115/21 kV, and a generator of 150 MVA, 21 kV, at a bus of
    `bus_kv`. The network of tests/power_station_units.rs."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 110.0, bus_kv)]
    pp.create_ext_grid(
        net, b[0], s_sc_max_mva=4000.0, rx_max=0.1, s_sc_min_mva=2000.0, rx_min=0.15,
        x0x_max=3.0, r0x0_max=0.2, x0x_min=3.0, r0x0_min=0.2,
    )  # fmt: skip
    pp.create_line_from_parameters(
        net, b[0], b[1], 12.0, r_ohm_per_km=0.1, x_ohm_per_km=0.4, c_nf_per_km=0.0, max_i_ka=1.0,
        r0_ohm_per_km=0.3, x0_ohm_per_km=1.2, c0_nf_per_km=0.0, endtemp_degree=80.0,
    )  # fmt: skip
    data = dict(
        sn_mva=150.0, vn_hv_kv=115.0, vn_lv_kv=21.0, vk_percent=16.0, vkr_percent=0.5, pfe_kw=0.0, i0_percent=0.0,
        shift_degree=150.0, vector_group="YNd", vk0_percent=15.0, vkr0_percent=0.5, mag0_percent=100.0, mag0_rx=0.0,
        si0_hv_partial=0.5, xn_ohm=10.0, power_station_unit=True, oltc=True,
    )  # fmt: skip
    data.update(trafo)
    unit = pp.create_transformer_from_parameters(net, b[1], b[2], **data)
    pp.create_gen(
        net, b[2], 100.0, vn_kv=21.0, sn_mva=150.0, xdss_pu=0.14, rdss_ohm=0.002, cos_phi=0.85, pg_percent=0.0,
        power_station_trafo=unit,
    )  # fmt: skip
    return net


def currents(net, calc_sc=perunit.calc_sc, **options):
    net = copy.deepcopy(net)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        calc_sc(net, **options)
    return net.res_bus_sc.ikss_ka.to_numpy()


def in_parallel(a, b):
    return a * b / (a + b)


def test_an_off_load_tap_is_what_pt_percent_says_and_nothing_else():
    # Without an on-load tap changer the factor K_SO has (1 - p_T). Where
    # pt_percent is not given, pandapower 3.5.6 takes the smaller of
    # (tap_max - tap_neutral) * tap_step_percent and
    # (tap_neutral - tap_min) * tap_step_percent in its place, with a
    # negative sign for the second: for taps of +-4 x 2.5 % that is -10 %,
    # which raises the impedance of the unit by 10 % and lowers the current
    # outside it, the opposite of what an off-load tap in use at +10 %
    # would do. The range of a tap changer is not a tap in use: perunit
    # reads pt_percent alone, and takes none where it is not given.
    taps = dict(tap_side="hv", tap_neutral=0, tap_min=-4, tap_max=4, tap_step_percent=2.5, tap_pos=0, tap_changer_type="Ratio")
    net = one_unit(oltc=False, **taps)
    theirs, ours = currents(net, sc.calc_sc), currents(net)
    assert theirs == pytest.approx([23.087246, 10.887304, 49.525207], abs=1e-6)
    assert ours == pytest.approx([23.263749, 11.130331, 49.525207], abs=1e-6)
    # 2.2 % at the high-voltage bus of the unit
    assert ours[1] / theirs[1] - 1 == pytest.approx(0.0223, abs=1e-4)
    # perunit's number is pandapower's for the same network with no tap in use, and with the taps left out
    assert ours == pytest.approx(currents(one_unit(oltc=False, pt_percent=0.0, **taps), sc.calc_sc), rel=1e-12)
    assert ours == pytest.approx(currents(one_unit(oltc=False), sc.calc_sc), rel=1e-12)
    # pandapower's is its own for p_T = -10 %
    assert theirs == pytest.approx(currents(one_unit(oltc=False, pt_percent=-10.0), sc.calc_sc), rel=1e-12)
    # and by hand, with K_SO = 110 / 21 * 21 / 115 * (1 - 0) * 1.1 / (1 + 0.14 sin(phi)):
    x_t = np.sqrt(0.16**2 - 0.005**2)
    k_so = 110.0 / 21.0 * 21.0 / 115.0 * 1.1 / (1.0 + 0.14 * np.sqrt(1.0 - 0.85**2))
    unit = k_so * ((115.0 / 21.0) ** 2 * complex(0.002, 0.14 * 21.0**2 / 150.0) + complex(0.005, x_t) * 115.0**2 / 150.0)
    x_q = 1.1 * 110.0**2 / 4000.0 / np.hypot(1.0, 0.1)
    grid = complex(0.1 * x_q, x_q) + 12.0 * complex(0.1, 0.4)
    assert ours[1] == pytest.approx(1.1 * 110.0 / (SQRT3 * abs(in_parallel(unit, grid))), rel=1e-12)
    # with an on-load tap changer neither reads it
    with_changer = one_unit(oltc=True, **taps)
    assert currents(with_changer) == pytest.approx(currents(with_changer, sc.calc_sc), rel=1e-12)


def test_a_line_to_earth_fault_at_a_generators_bus_sees_the_network_of_that_bus():
    # pandapower takes the network for faults outside the unit for a
    # line-to-earth fault at the generator's bus as well, and puts an
    # impedance of 1000 (1 + j) per unit on 1 MVA, 400 kilohm (1 + j) at
    # 20 kV, between every generator's bus and earth in the zero sequence,
    # which carries 0.07 A there. perunit takes the network of that bus, as
    # for the other faults, and a generator's neutral is isolated unless
    # net.earthing says otherwise.
    net = one_unit()
    ours, theirs = copy.deepcopy(net), copy.deepcopy(net)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sc.calc_sc(theirs, fault="1ph")
    perunit.calc_sc(ours, fault="1ph")
    assert theirs.res_bus_sc.ikss_ka[2] == pytest.approx(6.7e-5, abs=1e-6)
    assert ours.res_bus_sc.ikss_ka[2] == 0.0 and ours.res_bus_sc.zero_path[2] == 0
    # the positive-sequence impedance written there: pandapower's is that
    # of the network for faults outside, perunit's that of the three-phase fault at the bus
    three_phase = copy.deepcopy(net)
    perunit.calc_sc(three_phase)
    z = lambda table: complex(table.rk_ohm[2], table.xk_ohm[2])  # noqa: E731
    assert z(ours.res_bus_sc) == pytest.approx(z(three_phase.res_bus_sc), rel=1e-12)
    assert abs(z(theirs.res_bus_sc) / z(ours.res_bus_sc) - 1) == pytest.approx(0.0188, abs=1e-4)

    # With the neutral of the generator earthed through 1000 ohm, and
    # 0.08 ohm of its own in the zero sequence, by hand:
    # I"k1 = sqrt(3) c U_rG / |2 Z1 + Z0|, with the voltage of the
    # generator, Z1 of the three-phase fault at the bus, and
    # Z0 = K_G,S * 0.08j + 3 * 1000 ohm.
    net["earthing"] = pd.DataFrame({"element_type": ["gen"], "element": [0], "x0_ohm": [0.08], "rn_ohm": [1000.0]})
    perunit.calc_sc(net, fault="1ph", branch_results=True, bus=2)
    k_gs = 1.1 / (1.0 + 0.14 * np.sqrt(1.0 - 0.85**2))
    z1 = z(three_phase.res_bus_sc)
    by_hand = SQRT3 * 1.1 * 21.0 / abs(2 * z1 + k_gs * 0.08j + 3000.0)
    assert net.res_bus_sc.ikss_ka[2] == pytest.approx(by_hand, rel=1e-12)
    assert by_hand == pytest.approx(0.013337, abs=1e-6)  # 1.1 * 21 kV / sqrt(3) across 1000 ohm
    # the tables of that fault are those of the same network
    assert net.res_earthing_sc.ikss_e_ka[0] == pytest.approx(by_hand, rel=1e-9)
    assert net.res_earthing_sc.vm_n_kv[0] == pytest.approx(1000.0 * by_hand, rel=1e-9)


def test_the_branch_currents_of_a_fault_at_a_generators_bus_belong_to_its_current():
    # At the bus of a unit's generator the voltage of the fault is that of
    # the generator, c U_rG / sqrt(3). pandapower has it in the current at
    # the bus and not in the currents of the branches, which it calculates
    # with the nominal voltage of the bus: a generator of 21 kV at a bus of
    # 20 kV has branch currents that are 20/21 of those the same fault
    # drives. perunit's tables are those of the fault it reports.
    def branches(bus_kv, calc_sc):
        net = one_unit(bus_kv)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            if calc_sc is sc.calc_sc:
                calc_sc(net, bus=[1, 2], branch_results=True, return_all_currents=True)
                return net.res_bus_sc.ikss_ka[2], net.res_trafo_sc.xs(2, level=1).ikss_lv_ka[0], net.res_line_sc.xs(2, level=1).ikss_ka[0]
            calc_sc(net, bus=2, branch_results=True)
        return net.res_bus_sc.ikss_ka[2], net.res_trafo_sc.ikss_lv_ka[0], net.res_line_sc.ikss_ka[0], net

    # the bus at the generator's voltage: the two agree
    assert branches(21.0, perunit.calc_sc)[:3] == pytest.approx(branches(21.0, sc.calc_sc), rel=1e-9)
    # the bus at 20 kV: the same network in ohm, so the same currents
    at_21, at_20 = branches(21.0, perunit.calc_sc), branches(20.0, perunit.calc_sc)
    assert at_20[:3] == pytest.approx(at_21[:3], rel=1e-12)
    theirs = branches(20.0, sc.calc_sc)
    assert theirs[0] == pytest.approx(at_20[0], rel=1e-9)
    assert theirs[1] == pytest.approx(at_20[1] * 20.0 / 21.0, rel=1e-9)
    assert theirs[2] == pytest.approx(at_20[2] * 20.0 / 21.0, rel=1e-9)
    # By hand: what the transformer brings and what the generator feeds
    # add up to the current at the fault. The generator alone drives
    # c U_rG / (sqrt(3) K_G,S Z_G).
    net = at_20[3]
    k_gs = 1.1 / (1.0 + 0.14 * np.sqrt(1.0 - 0.85**2))
    generator = 1.1 * 21.0 / SQRT3 / (k_gs * complex(0.002, 0.14 * 21.0**2 / 150.0))
    fault = 1.1 * 21.0 / SQRT3 / complex(net.res_bus_sc.rk_ohm[2], net.res_bus_sc.xk_ohm[2])
    through_trafo = net.res_trafo_sc.ikss_lv_ka[0]
    assert abs(fault - generator) == pytest.approx(through_trafo, rel=1e-9)
    # the line and the transformer carry the same current, by the rated ratio
    assert net.res_line_sc.ikss_ka[0] == pytest.approx(through_trafo * 21.0 / 115.0, rel=1e-9)


def test_the_power_at_a_generators_bus_is_that_of_the_current():
    # S"k = sqrt(3) Un I"k. pandapower multiplies the power at the bus of a
    # unit's generator by U_rG / Un as a whole, the current only in the
    # part the voltage source drives: where a converter feeds the fault and
    # U_rG is not Un, its power is not that of its current.
    net = one_unit(20.0)
    pp.create_sgen(net, 1, 20.0, sn_mva=60.0, k=1.3)
    ours, theirs = copy.deepcopy(net), copy.deepcopy(net)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sc.calc_sc(theirs)
    perunit.calc_sc(ours)
    assert ours.res_bus_sc.ikss_ka.to_numpy() == pytest.approx(theirs.res_bus_sc.ikss_ka.to_numpy(), rel=1e-12)
    assert ours.res_bus_sc.skss_mw.to_numpy()[:2] == pytest.approx(theirs.res_bus_sc.skss_mw.to_numpy()[:2], rel=1e-12)
    ikss = ours.res_bus_sc.ikss_ka[2]
    assert ours.res_bus_sc.skss_mw[2] == pytest.approx(SQRT3 * 20.0 * ikss, rel=1e-12)
    # pandapower's is larger by 5 % of what the converter adds
    without = copy.deepcopy(net)
    without.sgen["in_service"] = False
    converter = ikss - currents(without)[2]
    assert converter > 0.1
    assert theirs.res_bus_sc.skss_mw[2] - ours.res_bus_sc.skss_mw[2] == pytest.approx(SQRT3 * 20.0 * converter * (21.0 / 20.0 - 1.0), rel=1e-9)


def test_two_units_at_one_bus_have_each_its_own_factor():
    # pandapower keeps the factors of a unit per bus: of two units at one
    # bus one overwrites the other. perunit keeps them per generator and per
    # transformer. The same case by hand: tests/power_station_units.rs.
    net = one_unit()
    second = pp.create_transformer_from_parameters(
        net, 1, 2, sn_mva=100.0, vn_hv_kv=120.0, vn_lv_kv=21.0, vk_percent=12.0, vkr_percent=0.5, pfe_kw=0.0, i0_percent=0.0,
        shift_degree=150.0, vector_group="Yd", vk0_percent=12.0, vkr0_percent=0.5, mag0_percent=100.0, mag0_rx=0.0,
        si0_hv_partial=0.5, power_station_unit=True, oltc=False, pt_percent=2.0,
    )  # fmt: skip
    pp.create_gen(
        net, 2, 60.0, vn_kv=21.0, sn_mva=100.0, xdss_pu=0.16, rdss_ohm=0.005, cos_phi=0.9, pg_percent=7.5,
        power_station_trafo=second,
    )  # fmt: skip
    ours, theirs = currents(net), currents(net, sc.calc_sc)
    assert theirs == pytest.approx([24.659949, 13.340715, 79.604370], abs=1e-6)
    assert ours == pytest.approx([24.536973, 13.122391, 77.334964], abs=1e-6)
    # Node equations of buses 1 and 2 in ohm, bus 2 at 21 kV: a
    # transformer of ratio n and impedance z at its high-voltage side
    # carries (v1 - n v2) / z into bus 1.
    sin_a, sin_b = np.sqrt(1.0 - 0.85**2), np.sqrt(1.0 - 0.9**2)
    x_a, x_b = np.sqrt(0.16**2 - 0.005**2), np.sqrt(0.12**2 - 0.005**2)
    t_a, t_b = complex(0.005, x_a) * 115.0**2 / 150.0, complex(0.005, x_b) * 120.0**2 / 100.0
    g_a, g_b = complex(0.002, 0.14 * 21.0**2 / 150.0), complex(0.005, 0.16 * 21.0**2 / 100.0)
    n_a, n_b = 115.0 / 21.0, 120.0 / 21.0
    x_q = 1.1 * 110.0**2 / 4000.0 / np.hypot(1.0, 0.1)
    grid = complex(0.1 * x_q, x_q) + 12.0 * complex(0.1, 0.4)
    k_s = (110.0 / 21.0) ** 2 * (21.0 / 115.0) ** 2 * 1.1 / (1.0 + abs(0.14 - x_a) * sin_a)
    k_so = 110.0 / (21.0 * 1.075) * 21.0 / 120.0 * (1.0 - 0.02) * 1.1 / (1.0 + 0.16 * sin_b)
    k_gs, k_gso = 1.1 / (1.0 + 0.14 * sin_a), 1.1 / (1.0 + 0.16 * sin_b) / 1.075

    def impedances(ka, kb, kga, kgb):
        y = np.array(
            [
                [1 / grid + 1 / (ka * t_a) + 1 / (kb * t_b), -(n_a / (ka * t_a) + n_b / (kb * t_b))],
                [-(n_a / (ka * t_a) + n_b / (kb * t_b)), n_a**2 / (ka * t_a) + n_b**2 / (kb * t_b) + 1 / (kga * g_a) + 1 / (kgb * g_b)],
            ]
        )
        return np.linalg.inv(y).diagonal()

    outside = 1.1 * 110.0 / (SQRT3 * abs(impedances(k_s, k_so, k_s, k_so)[0]))
    at_generators = 1.1 * 21.0 / (SQRT3 * abs(impedances(1.0, 1.0, k_gs, k_gso)[1]))
    assert ours[1:] == pytest.approx([outside, at_generators], rel=1e-12)


def test_a_generator_that_is_no_unit_at_the_bus_of_a_units_generator_has_its_own_factor():
    # A second generator at the bus of a unit's generator that names no
    # transformer: 30 MVA, x"d = 0.2, cos(phi) = 0.8. pandapower keeps the
    # factors per bus, so this generator has those of the unit, K_S for
    # faults outside and K_G,S at the bus, with the reactance and the power
    # factor of the other machine in them. perunit gives it its own K_G:
    # with the nominal voltage of the bus for faults outside, and for a
    # fault at the bus with the rated voltage of the unit's generator,
    # which is the voltage of that fault. Then what it feeds into a fault
    # at its terminals is its own, c / c_max * U_rG (1 + x"d sin(phi)) /
    # (sqrt(3) Z_G), and the current does not depend on the nominal voltage
    # the bus is given. The same by hand: tests/power_station_units.rs.
    x_q = 1.1 * 110.0**2 / 4000.0 / np.hypot(1.0, 0.1)
    grid = complex(0.1 * x_q, x_q) + 12.0 * complex(0.1, 0.4)
    x_t = np.sqrt(0.16**2 - 0.005**2)
    sin_phi = np.sqrt(1.0 - 0.85**2)
    k_s = (110.0 / 21.0) ** 2 * (21.0 / 115.0) ** 2 * 1.1 / (1.0 + abs(0.14 - x_t) * sin_phi)
    k_gs = 1.1 / (1.0 + 0.14 * sin_phi)
    t2 = (115.0 / 21.0) ** 2
    z_g = complex(0.002, 0.14 * 21.0**2 / 150.0)
    z_t = complex(0.005, x_t) * 115.0**2 / 150.0

    def by_hand(rated_kv, factor_outside, factor_at_the_bus):
        other = complex(0.01, 0.2 * rated_kv**2 / 30.0)
        unit = k_s * z_t + t2 * in_parallel(k_s * z_g, factor_outside * other)
        at_the_bus = in_parallel(in_parallel(k_gs * z_g, factor_at_the_bus * other), (z_t + grid) / t2)
        return [1.1 * 110.0 / (SQRT3 * abs(in_parallel(unit, grid))), 1.1 * 21.0 / (SQRT3 * abs(at_the_bus))]

    def with_generator(rated_kv, bus_kv):
        net = one_unit(bus_kv=bus_kv)
        pp.create_gen(net, 2, 10.0, vn_kv=rated_kv, sn_mva=30.0, xdss_pu=0.2, rdss_ohm=0.01, cos_phi=0.8, pg_percent=0.0)
        return net

    for rated_kv in (21.0, 20.0):
        own = 1.1 / (1.0 + 0.2 * 0.6) / rated_kv  # K_G without the voltage of the source
        at_the_bus = {}
        for bus_kv in (20.0, 21.0):
            ours = currents(with_generator(rated_kv, bus_kv))
            assert ours[1:] == pytest.approx(by_hand(rated_kv, bus_kv * own, 21.0 * own), rel=1e-12)
            at_the_bus[bus_kv] = ours[2]
        assert at_the_bus[20.0] == pytest.approx(at_the_bus[21.0], rel=1e-12)
    net = with_generator(21.0, 20.0)
    ours, theirs = currents(net), currents(net, sc.calc_sc)
    assert ours == pytest.approx([23.353541, 11.257024, 54.141855], abs=1e-6)
    assert theirs == pytest.approx([23.346769, 11.247406, 53.951203], abs=1e-6)
    # 0.03 %, 0.09 % and 0.35 % more than pandapower
    assert ours / theirs - 1 == pytest.approx([0.00029, 0.00086, 0.00353], abs=1e-5)
    # pandapower's are the numbers of the unit's factors on both generators
    assert theirs[1:] == pytest.approx(by_hand(21.0, k_s, k_gs), rel=1e-9)
    # At the bus the current is the unit's own 49.525 kA and what the
    # other generator feeds into a fault at its terminals,
    # 21 kV * 1.12 / (sqrt(3) * 2.940 ohm) = 4.619 kA, added as complex numbers.
    alone = 1.1 * 21.0 / SQRT3 / in_parallel(k_gs * z_g, (z_t + grid) / t2)
    its_own = 21.0 * (1.0 + 0.2 * 0.6) / SQRT3 / complex(0.01, 0.2 * 21.0**2 / 30.0)
    assert abs(alone) == pytest.approx(49.525207, abs=1e-6) and abs(its_own) == pytest.approx(4.619, abs=1e-3)
    assert ours[2] == pytest.approx(abs(alone + its_own), rel=1e-12)
    # A generator of 20 kV there: pandapower also takes its 20 kV for the
    # voltage at the fault, 5 % less at the generators' bus.
    net = with_generator(20.0, 20.0)
    ours, theirs = currents(net), currents(net, sc.calc_sc)
    assert ours == pytest.approx([23.359055, 11.264869, 54.372740], abs=1e-6)
    assert theirs == pytest.approx([23.357451, 11.262589, 51.814219], abs=1e-6)
    assert theirs[2] == pytest.approx(by_hand(20.0, k_s, k_gs)[1] * 20.0 / 21.0, rel=1e-9)
    # the same for the other faults and for the lowest currents
    for options in (dict(fault="2ph"), dict(case="min"), dict(ip=True, ith=True)):
        table = {}
        for bus_kv in (20.0, 21.0):
            net = with_generator(21.0, bus_kv)
            perunit.calc_sc(net, bus=2, **options)
            table[bus_kv] = net.res_bus_sc.loc[2, [c for c in net.res_bus_sc.columns if c != "skss_mw"]].to_numpy(dtype=float)
        assert table[20.0] == pytest.approx(table[21.0], rel=1e-12)


def zero_sequence_by_hand(group, hv_kv, lv_kv, xn_ohm=0.0, as_pandapower=False):
    """Line-to-earth faults of `beside_the_generator`, highest currents, in
    ohm: at bus 3, and for YNyn at bus 1 as well.

    The zero-sequence short-circuit impedance of the transformer is
    `vk0_percent` of `U_rT^2 / S_rT` of the winding it is seen from, and
    has the factor K_S of the unit. The magnetising impedance, 60 % of
    100 % / 15 % with R/X = 0.1, has none, and neither has `xn_ohm` at the
    neutral of the low-voltage star, which counts three times. In Dyn the
    short-circuit impedance is between the low-voltage bus and earth, in
    Yyn in series with the magnetising impedance, in YNyn 30 % of it is at
    the high-voltage side of the magnetising impedance and 70 % at the
    other.

    `as_pandapower`: what pandapower 3.5.6 has for a transformer that is
    marked `power_station_unit`, as its numbers show: the short-circuit
    impedance times ((U_rTHV / U_nHV) / (U_rTLV / U_nLV))^2, three times
    the impedance at the neutral times (U_nLV / U_nHV)^2, and its
    400 kilohm (1 + j) between the generator's bus and earth."""
    assert group in ("Dyn", "Yyn") or (group == "YNyn" and xn_ohm == 0.0)
    x_q = 1.1 * 110.0**2 / 4000.0 / np.hypot(1.0, 0.1)
    grid = complex(0.1 * x_q, x_q) + 12.0 * complex(0.1, 0.4)
    grid0 = complex(0.6 * x_q, 3.0 * x_q) + 12.0 * complex(0.3, 1.2)
    line, line0 = 2.0 * complex(0.1, 0.3), 2.0 * complex(0.4, 1.2)
    x_t = np.sqrt(0.16**2 - 0.005**2)
    k_s = (110.0 / 21.0) ** 2 * (lv_kv / hv_kv) ** 2 * 1.1 / (1.0 + abs(0.14 - x_t) * np.sqrt(1.0 - 0.85**2))
    t2 = (hv_kv / lv_kv) ** 2
    z_g = complex(0.002, 0.14 * 21.0**2 / 150.0)
    z_t = complex(0.005, x_t) * hv_kv**2 / 150.0  # at the high-voltage winding
    z0 = complex(0.005, np.sqrt(0.15**2 - 0.005**2)) * lv_kv**2 / 150.0  # at the low-voltage winding
    neutral = 3.0 * complex(0.0, xn_ohm)
    x_m = 0.15 * 0.6 * lv_kv**2 / 150.0 / np.hypot(1.0, 0.1)
    z_m = complex(0.1 * x_m, x_m)
    beside = lambda z: z  # noqa: E731, what else joins the generator's bus to earth: nothing
    if as_pandapower:
        z0 *= ((hv_kv / 110.0) / (lv_kv / 20.0)) ** 2
        neutral *= (20.0 / 110.0) ** 2
        beside = lambda z: in_parallel(z, 1000.0 * 20.0**2 * (1.0 + 1.0j))  # noqa: E731
    z1 = line + in_parallel(k_s * z_g, (k_s * z_t + grid) / t2)
    if group == "Dyn":
        return {3: SQRT3 * 1.1 * 20.0 / abs(2.0 * z1 + line0 + beside(k_s * z0 + neutral))}
    if group == "Yyn":
        return {3: SQRT3 * 1.1 * 20.0 / abs(2.0 * z1 + line0 + beside(k_s * z0 + z_m + neutral))}
    z1_hv = in_parallel(k_s * (t2 * z_g + z_t), grid)
    at_hv, at_lv = k_s * 0.3 * z0, k_s * 0.7 * z0
    from_hv = at_hv + (in_parallel(z_m, at_lv + 1000.0 * 20.0**2 * (1.0 + 1.0j)) if as_pandapower else z_m)
    return {
        1: SQRT3 * 1.1 * 110.0 / abs(2.0 * z1_hv + in_parallel(grid0, from_hv * t2)),
        3: SQRT3 * 1.1 * 20.0 / abs(2.0 * z1 + line0 + beside(at_lv + in_parallel(z_m, at_hv + grid0 / t2))),
    }


def test_the_zero_sequence_of_a_unit_transformer_is_at_the_winding_it_belongs_to():
    # A unit transformer with an earthed star at its low-voltage side (Dyn,
    # Yyn, YNyn). For a transformer that is marked power_station_unit,
    # pandapower 3.5.6 converts the zero-sequence short-circuit impedance
    # and what is at the neutral with the rated and the nominal voltage of
    # the high-voltage side, in every vector group. Without the mark it
    # converts both with those of the side they are at, as perunit does
    # with or without it (the test of every vector group above). So in
    # pandapower:
    #
    # * with rated voltages that are not the nominal ones of the buses the
    #   short-circuit impedance is ((U_rTHV / U_nHV) / (U_rTLV / U_nLV))^2
    #   times what it is: 9.3 % more with 115/20 kV between buses of 110
    #   and 20 kV, where a line-to-earth fault beside the generator's bus
    #   then has 0.7 % less current; 9.3 % less with 110/21 kV, 0.9 % more
    #   current;
    # * a reactor at the neutral of the low-voltage star counts
    #   (U_nLV / U_nHV)^2 of what it is, a thirtieth between 110 and 20 kV:
    #   with 2 ohm there pandapower has 7.8 kA where 3.6 kA flow.
    #
    # In perunit the mark of a unit changes the factor of the short-circuit
    # impedance, K_S for K_T, and nothing else. By hand, in ohm.
    pinned = {  # (group, rated voltages, ohm at the neutral): perunit, pandapower at bus 3, and at bus 1 for YNyn
        ("Dyn", 115.0, 20.0, 0.0): {3: (8.288674, 8.230202)},
        ("Dyn", 110.0, 21.0, 0.0): {3: (7.908454, 7.980478)},
        ("Dyn", 115.0, 21.0, 0.0): {3: (8.054988, 8.061283)},
        ("Yyn", 115.0, 20.0, 0.0): {3: (7.882859, 7.829851)},
        ("Yyn", 110.0, 21.0, 0.0): {3: (7.501478, 7.566375)},
        ("Yyn", 115.0, 21.0, 0.0): {3: (7.633451, 7.639116)},
        ("YNyn", 115.0, 20.0, 0.0): {1: (10.301140, 10.223059), 3: (8.146130, 8.105750)},
        ("YNyn", 110.0, 21.0, 0.0): {1: (10.297027, 10.387681), 3: (7.796539, 7.846217)},
        ("YNyn", 115.0, 21.0, 0.0): {1: (10.139264, 10.147002), 3: (7.925463, 7.929809)},
        ("Dyn", 110.0, 20.0, 2.0): {3: (3.601973, 7.834167)},
        ("Dyn", 115.0, 21.0, 2.0): {3: (3.581709, 7.747016)},
        ("Yyn", 110.0, 20.0, 2.0): {3: (3.522081, 7.469877)},
        ("Yyn", 115.0, 21.0, 2.0): {3: (3.494801, 7.355742)},
    }
    sizes = {}
    for (group, hv_kv, lv_kv, xn_ohm), buses in pinned.items():
        net = beside_the_generator(group, hv_kv, lv_kv, xn_ohm)
        ours, theirs = currents(net, fault="1ph"), currents(net, sc.calc_sc, fault="1ph")
        by_hand = zero_sequence_by_hand(group, hv_kv, lv_kv, xn_ohm)
        as_pandapower = zero_sequence_by_hand(group, hv_kv, lv_kv, xn_ohm, as_pandapower=True)
        assert by_hand.keys() == buses.keys()
        for bus, (perunits, pandapowers) in buses.items():
            where = (group, hv_kv, lv_kv, xn_ohm, bus)
            assert ours[bus] == pytest.approx(perunits, abs=1e-6) and theirs[bus] == pytest.approx(pandapowers, abs=1e-6), where
            assert ours[bus] == pytest.approx(by_hand[bus], rel=1e-12), where
            assert theirs[bus] == pytest.approx(as_pandapower[bus], rel=1e-9), where
            sizes[where] = ours[bus] / theirs[bus] - 1
        # at the 110 kV buses a transformer without a star earthed there is not seen
        if group != "YNyn":
            assert ours[:2] == pytest.approx(theirs[:2], rel=1e-12)
    without_reactor = [size for where, size in sizes.items() if where[3] == 0.0]
    assert min(without_reactor) == pytest.approx(-0.0090, abs=1e-4) and sizes[("Dyn", 110.0, 21.0, 0.0, 3)] == min(without_reactor)
    assert max(without_reactor) == pytest.approx(0.0076, abs=1e-4) and sizes[("YNyn", 115.0, 20.0, 0.0, 1)] == max(without_reactor)
    assert sizes[("Dyn", 110.0, 20.0, 2.0, 3)] == pytest.approx(-0.540, abs=1e-3)
    # at the nominal voltages and with nothing at the neutral the two ways are one
    for group in ("Dyn", "Yyn", "YNyn"):
        ours = currents(beside_the_generator(group, 110.0, 20.0), fault="1ph")
        by_hand = zero_sequence_by_hand(group, 110.0, 20.0)
        assert [ours[bus] for bus in by_hand] == pytest.approx(list(by_hand.values()), rel=1e-12)
        net = with_pandapowers_generator_impedance(beside_the_generator(group, 110.0, 20.0))
        as_pandapower = zero_sequence_by_hand(group, 110.0, 20.0, as_pandapower=True)
        theirs = currents(net, sc.calc_sc, fault="1ph")
        assert [theirs[bus] for bus in as_pandapower] == pytest.approx(list(as_pandapower.values()), rel=1e-9)
        assert currents(net, fault="1ph")[[0, 1, 3]] == pytest.approx(theirs[[0, 1, 3]], rel=1e-9)
    # The reactor without the mark: the two agree, at 3.6 kA.
    for group in ("Dyn", "Yyn"):
        net = with_pandapowers_generator_impedance(beside_the_generator(group, 110.0, 20.0, xn_ohm=2.0))
        net.gen["power_station_trafo"] = np.nan
        net.trafo["power_station_unit"] = False
        size, where = difference(net, dict(fault="1ph"))
        assert size < 1e-9, f"{group} with 2 ohm, without the mark: {where} differs by {size:.2e}"
        assert 3.5 < currents(net, fault="1ph")[3] < 3.7


def test_a_missing_value_in_oltc_is_no_tap_changer():
    # NaN in trafo.oltc: a flag that is not given is off in perunit, here
    # as in every other column of flags, so the unit has K_SO. pandapower
    # reads the column with astype(bool), which makes NaN True, so there
    # the unit has K_S: 0.4 % less at the high-voltage bus of the unit.
    # None in the column, or no column at all, pandapower reads as no tap
    # changer too. Its create function writes False, so NaN is in tables
    # that were edited or come from elsewhere.
    net = one_unit()
    net.trafo["oltc"] = np.nan
    ours, theirs = currents(net), currents(net, sc.calc_sc)
    assert ours == pytest.approx([23.263749, 11.130331, 49.525207], abs=1e-6)
    assert theirs == pytest.approx([23.232796, 11.087194, 49.525207], abs=1e-6)
    assert ours[1] / theirs[1] - 1 == pytest.approx(0.0039, abs=1e-4)
    assert ours == pytest.approx(currents(one_unit(oltc=False)), rel=1e-12)
    assert theirs == pytest.approx(currents(one_unit(oltc=True), sc.calc_sc), rel=1e-12)
    for missing in ("none", "no column"):
        net = one_unit()
        if missing == "none":
            net.trafo["oltc"] = None
        else:
            del net.trafo["oltc"]
        assert currents(net) == pytest.approx(ours, rel=1e-12)
        assert currents(net, sc.calc_sc) == pytest.approx(ours, rel=1e-12)


def test_the_zero_sequence_impedance_of_a_units_generator_has_the_factor_of_its_network():
    # The neutral of the unit's generator earthed through 2 ohm of
    # reactance, 0.02 + 0.2j ohm of its own in the zero sequence, and 2 km
    # of line from its bus to bus 3. The generator's own impedance has the
    # factor the generator has in the network of the fault, K_G,S = 1.024
    # at its bus and K_S = 0.996 beside it; what is at the neutral has
    # none. The same by hand: tests/power_station_units.rs.
    net = beside_the_generator("YNd", 115.0, 21.0)
    net["earthing"] = pd.DataFrame({"element_type": ["gen"], "element": [0], "r0_ohm": [0.02], "x0_ohm": [0.2], "xn_ohm": [2.0]})
    perunit.calc_sc(net, fault="1ph")
    x_q = 1.1 * 110.0**2 / 4000.0 / np.hypot(1.0, 0.1)
    grid = complex(0.1 * x_q, x_q) + 12.0 * complex(0.1, 0.4)
    x_t = np.sqrt(0.16**2 - 0.005**2)
    sin_phi = np.sqrt(1.0 - 0.85**2)
    k_s = (110.0 / 21.0) ** 2 * (21.0 / 115.0) ** 2 * 1.1 / (1.0 + abs(0.14 - x_t) * sin_phi)
    k_gs = 1.1 / (1.0 + 0.14 * sin_phi)
    t2 = (115.0 / 21.0) ** 2
    z_g = complex(0.002, 0.14 * 21.0**2 / 150.0)
    z_t = complex(0.005, x_t) * 115.0**2 / 150.0
    own, neutral = complex(0.02, 0.2), 3.0 * 2.0j

    def at_the_generator(factor):
        z1 = in_parallel(k_gs * z_g, (z_t + grid) / t2)
        return SQRT3 * 1.1 * 21.0 / abs(2.0 * z1 + factor * own + neutral)

    def beside_it(factor):
        z1 = 2.0 * complex(0.1, 0.3) + in_parallel(k_s * z_g, (k_s * z_t + grid) / t2)
        return SQRT3 * 1.1 * 20.0 / abs(2.0 * z1 + 2.0 * complex(0.4, 1.2) + factor * own + neutral)

    assert net.res_bus_sc.ikss_ka[2] == pytest.approx(at_the_generator(k_gs), rel=1e-12)
    assert net.res_bus_sc.ikss_ka[3] == pytest.approx(beside_it(k_s), rel=1e-12)
    assert net.res_bus_sc.ikss_ka[[2, 3]].to_numpy() == pytest.approx([5.933389, 3.663495], abs=1e-6)
    # What the comparisons above tell apart: with no factor or with that of
    # the other network the current at the generator's bus is larger by
    # 7.3e-4 and 8.5e-4; beside it, with K_G,S it is smaller by 5.5e-4, and
    # with no factor by 7.8e-5, K_S being that near to one.
    assert at_the_generator(1.0) / at_the_generator(k_gs) - 1 == pytest.approx(7.3e-4, abs=2e-5)
    assert at_the_generator(k_s) / at_the_generator(k_gs) - 1 == pytest.approx(8.5e-4, abs=2e-5)
    assert beside_it(k_gs) / beside_it(k_s) - 1 == pytest.approx(-5.5e-4, abs=2e-5)
    assert beside_it(1.0) / beside_it(k_s) - 1 == pytest.approx(-7.8e-5, abs=2e-6)


# --- what is refused ------------------------------------------------------------


def test_a_unit_whose_data_do_not_fit_together_is_refused_by_name():
    def refused(change, message, **options):
        net = one_unit()
        change(net)
        for fault in ("3ph", "1ph"):
            with pytest.raises(perunit.NetworkError, match=message):
                perunit.calc_sc(net, fault=fault, **options)

    refused(lambda net: net.gen.__setitem__("power_station_trafo", 3), r"gen\[0\]\.power_station_trafo names a transformer that does not exist")
    # pandapower gives such a transformer K_T and K_S at once: 0.6 % more at its high-voltage bus
    refused(
        lambda net: net.trafo.__setitem__("power_station_unit", False),
        r"gen\[0\]\.power_station_trafo names a transformer whose power_station_unit is not set",
    )
    unmarked = one_unit(power_station_unit=False)
    assert currents(unmarked, sc.calc_sc)[1] / currents(one_unit(), sc.calc_sc)[1] - 1 == pytest.approx(0.0060, abs=1e-4)
    refused(
        lambda net: pp.create_gen(net, 2, 50.0, vn_kv=21.0, sn_mva=60.0, xdss_pu=0.2, rdss_ohm=0.01, cos_phi=0.9, power_station_trafo=0),
        r"gen\[1\]\.power_station_trafo names a transformer that another generator in service names already",
    )
    refused(
        lambda net: net.gen.__setitem__("bus", 1),
        r"gen\[0\]\.power_station_trafo names a transformer whose low-voltage side is not at the bus of the generator",
    )
    refused(lambda net: (net.trafo.__setitem__("oltc", False), net.trafo.__setitem__("pt_percent", 100.0)), r"trafo\[0\]\.pt_percent has to be")
    refused(lambda net: (net.trafo.__setitem__("oltc", False), net.trafo.__setitem__("pt_percent", -np.inf)), r"trafo\[0\]\.pt_percent has to be")
    refused(lambda net: net.gen.__setitem__("pg_percent", -100.0), r"gen\[0\]\.pg_percent has to be")
    refused(lambda net: net.gen.__setitem__("cos_phi", 1.1), r"gen\[0\]\.cos_phi has to be between 0 and 1")
    refused(lambda net: net.gen.__setitem__("xdss_pu", np.nan), r"gen\[0\]\.xdss_pu has no usable value")
    refused(lambda net: net.trafo.__setitem__("vn_lv_kv", np.nan), r"trafo\[0\]\.vn_lv_kv has no usable value")
    # A factor above zero that leaves the transformer an impedance without
    # a reciprocal: said by name, not by the solver. The same where the
    # admittance is still a number and the impedance at the equivalent
    # frequency of method C is none: from x"d = 3.0e153 (3.1e153 without a
    # tap changer) the admittance of the transformer is above 1.34e154
    # p.u., the root of the largest number there is, and the matrix for
    # that frequency takes the impedance back from it. Whichever bus is
    # asked for: the network for faults outside the units is always made.
    unusable = r"gen\[0\]\.power_station_trafo names a transformer that has no usable impedance with the correction factor"
    for oltc in (True, False):
        for xdss in (3.2e153, 1e154, 1e158, 1e161, 1e162, 1e300):
            for options in ({}, {"bus": 2}, {"bus": 1, "branch_results": True}, {"ip": True, "ith": True, "case": "min"}):
                refused(lambda net: (net.trafo.__setitem__("oltc", oltc), net.gen.__setitem__("xdss_pu", xdss)), unusable, **options)
        # just below, the network is calculated
        net = one_unit(oltc=oltc)
        net.gen["xdss_pu"] = 2.9e153
        for fault in ("3ph", "1ph"):
            perunit.calc_sc(net, fault=fault, ip=True)
            assert np.isfinite(net.res_bus_sc.ikss_ka).all()
    # without a tap changer K_SO has 1 / (1 + p_G); with one K_S has the squares of the rated voltages
    refused(lambda net: (net.trafo.__setitem__("oltc", False), net.gen.__setitem__("pg_percent", 1e160)), unusable)
    refused(lambda net: net.trafo.__setitem__("vn_hv_kv", 1e80), unusable)
    refused(lambda net: net.gen.__setitem__("vn_kv", 1e78), unusable)
    # An impedance that the factor makes zero outright (K_SO has the rated
    # voltage of the low-voltage winding, and so has the impedance, twice):
    # the unit is named. A transformer without impedance in its own
    # columns is said to be that, as any transformer is.
    refused(lambda net: (net.trafo.__setitem__("oltc", False), net.trafo.__setitem__("vn_lv_kv", 1e-120)), unusable)
    refused(lambda net: (net.trafo.__setitem__("vk_percent", 0.0), net.trafo.__setitem__("vkr_percent", 0.0)), r"trafo\[0\] has no series impedance")
    # The zero sequence has the factor too. With 1e-150 % there, nothing at
    # the neutral and K_SO = 9e-21 (p_G = 1e22 %) the positive sequence is
    # usable and the zero-sequence impedance has no reciprocal: faults that
    # need the zero sequence are refused by the name of the unit, the
    # others are calculated. With a tap changer p_G is not read.
    net = one_unit(oltc=False, vk0_percent=1e-150, vkr0_percent=0.0, xn_ohm=0.0)
    net.gen["pg_percent"] = 1e22
    for fault in ("3ph", "2ph"):
        perunit.calc_sc(net, fault=fault)
    for fault in ("1ph", "2ph-g"):
        with pytest.raises(perunit.NetworkError, match=unusable):
            perunit.calc_sc(net, fault=fault)
    net.trafo["oltc"] = True
    perunit.calc_sc(net, fault="1ph")
    # In the network of a fault at the generator's bus the transformer has
    # no factor. One of 1e-200 MVA has no usable impedance there, while
    # x"d = 1e100 gives it one outside (K_S = 2e-100): faults elsewhere are
    # calculated, and the refusal says which network it is about.
    net = one_unit(sn_mva=1e-200)
    net.gen["xdss_pu"] = 1e100
    perunit.calc_sc(net, bus=[0, 1])
    with pytest.raises(
        perunit.NetworkError,
        match=r"gen\[0\]\.power_station_trafo names a transformer that has no usable impedance in the network of a fault at the generator's bus",
    ):
        perunit.calc_sc(net, bus=2)
    # The admittances of the two-port can be what says it. A high-voltage
    # winding rated 1e-152 kV gives the transformer a ratio of about 1e-154,
    # and the admittance at its high-voltage side is the series admittance
    # over the square of the ratio: not finite, while the series impedance
    # is a number with a reciprocal. Without a tap changer K_SO has the
    # ratio of the rated voltages and the network for faults outside the
    # unit is made; that of a fault at the generator's bus has no factor
    # against the ratio, and the unit is named. A fault that needs the zero
    # sequence does not get that far: the zero sequence of the network
    # outside has the factor and the ratio, and names the unit for it.
    net = one_unit(oltc=False, vn_hv_kv=1e-152)
    for fault in ("3ph", "2ph"):
        with pytest.raises(
            perunit.NetworkError,
            match=r"gen\[0\]\.power_station_trafo names a transformer that has no usable impedance in the network of a fault at the generator's bus",
        ):
            perunit.calc_sc(net, bus=2, fault=fault)
    for fault in ("1ph", "2ph-g"):
        with pytest.raises(perunit.NetworkError, match=unusable):
            perunit.calc_sc(net, bus=2, fault=fault)

    def second_unit(net):
        trafo = pp.create_transformer_from_parameters(
            net, 1, 2, sn_mva=100.0, vn_hv_kv=115.0, vn_lv_kv=21.0, vk_percent=12.0, vkr_percent=0.5, pfe_kw=0.0, i0_percent=0.0,
            shift_degree=150.0, vector_group="Yd", vk0_percent=12.0, vkr0_percent=0.5, power_station_unit=True, oltc=True,
        )  # fmt: skip
        pp.create_gen(net, 2, 50.0, vn_kv=20.0, sn_mva=60.0, xdss_pu=0.2, rdss_ohm=0.01, cos_phi=0.9, power_station_trafo=trafo)

    refused(second_unit, r"gen\[1\]\.vn_kv differs from that of another generator of a power station unit at the same bus")
    # the generator behind a closed bus-bus switch is at the bus of its transformer
    net = one_unit()
    busbar = pp.create_bus(net, 20.0)
    pp.create_switch(net, 2, busbar, "b", closed=True)
    net.gen["bus"] = busbar
    expected = currents(one_unit())
    assert currents(net) == pytest.approx([*expected, expected[2]], rel=1e-12)
    # a generator out of service names nothing
    net = one_unit()
    net.gen["power_station_trafo"] = 3
    net.gen["in_service"] = False
    perunit.calc_sc(net)


def two_units_with_labels():
    """The network of `one_unit` with a second unit at the 110 kV bus,
    its generator at a bus of its own (bus 3, 10 kV): a transformer of
    100 MVA, 120/10.5 kV, without a tap changer, and a generator of
    100 MVA, 10.5 kV. The labels are not the positions of the rows: the
    transformers are 5 and 9, the generators 7 and 3."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 110.0, 20.0, 10.0)]
    pp.create_ext_grid(
        net, b[0], s_sc_max_mva=4000.0, rx_max=0.1, s_sc_min_mva=2000.0, rx_min=0.15,
        x0x_max=3.0, r0x0_max=0.2, x0x_min=3.0, r0x0_min=0.2,
    )  # fmt: skip
    pp.create_line_from_parameters(
        net, b[0], b[1], 12.0, r_ohm_per_km=0.1, x_ohm_per_km=0.4, c_nf_per_km=0.0, max_i_ka=1.0,
        r0_ohm_per_km=0.3, x0_ohm_per_km=1.2, c0_nf_per_km=0.0, endtemp_degree=80.0,
    )  # fmt: skip
    pp.create_transformer_from_parameters(
        net, b[1], b[2], index=5, sn_mva=150.0, vn_hv_kv=115.0, vn_lv_kv=21.0, vk_percent=16.0, vkr_percent=0.5, pfe_kw=0.0,
        i0_percent=0.0, shift_degree=150.0, vector_group="YNd", vk0_percent=15.0, vkr0_percent=0.5, mag0_percent=100.0,
        mag0_rx=0.0, si0_hv_partial=0.5, xn_ohm=10.0, power_station_unit=True, oltc=True,
    )  # fmt: skip
    pp.create_gen(
        net, b[2], 100.0, index=7, vn_kv=21.0, sn_mva=150.0, xdss_pu=0.14, rdss_ohm=0.002, cos_phi=0.85, pg_percent=0.0,
        power_station_trafo=5,
    )  # fmt: skip
    pp.create_transformer_from_parameters(
        net, b[1], b[3], index=9, sn_mva=100.0, vn_hv_kv=120.0, vn_lv_kv=10.5, vk_percent=12.0, vkr_percent=0.5, pfe_kw=0.0,
        i0_percent=0.0, shift_degree=150.0, vector_group="Yd", vk0_percent=12.0, vkr0_percent=0.5, mag0_percent=100.0,
        mag0_rx=0.0, si0_hv_partial=0.5, power_station_unit=True, oltc=False, pt_percent=2.0,
    )  # fmt: skip
    pp.create_gen(
        net, b[3], 60.0, index=3, vn_kv=10.5, sn_mva=100.0, xdss_pu=0.16, rdss_ohm=0.005, cos_phi=0.9, pg_percent=7.5,
        power_station_trafo=9,
    )  # fmt: skip
    return net


def test_a_refusal_names_the_unit_it_is_about_by_its_labels():
    # Every refusal of a unit, once for each of two units: what is said has
    # the label of that unit's generator or transformer, which is not its
    # position in the table and not the label of the other unit.
    net = two_units_with_labels()
    assert list(net.gen.index) == [7, 3] and list(net.trafo.index) == [5, 9]
    for options in (dict(), dict(fault="2ph", case="min")):
        size, where = difference(net, options)
        assert size < 1e-9, f"{where} differs by {size:.2e}"

    def refused(change, message, **options):
        net = two_units_with_labels()
        change(net)
        for fault in ("3ph", "1ph"):
            with pytest.raises(perunit.NetworkError) as error:
                perunit.calc_sc(net, fault=fault, **options)
            assert str(error.value).startswith(message), str(error.value)

    def setter(table, label, **values):
        def change(net):
            for column, value in values.items():
                net[table].loc[label, column] = value

        return change

    for generator, trafo, bus in ((7, 5, 2), (3, 9, 3)):
        other_bus = 5 - bus
        named = f"gen[{generator}].power_station_trafo names a transformer "
        unusable = named + "that has no usable impedance with the correction factor of the power station unit: check the rated values of both"
        # no usable impedance with the factor: at the power frequency
        # (1e300), at the equivalent frequency only (1e154, 1e158), zero
        # outright; whichever bus is asked for
        for xdss in (1e300, 1e158, 1e154):
            for options in ({}, {"bus": bus}, {"bus": other_bus}, {"bus": 1, "branch_results": True}):
                refused(setter("gen", generator, xdss_pu=xdss), unusable, **options)

        def zero_outright(net):
            net.trafo.loc[trafo, "oltc"] = False
            net.trafo.loc[trafo, "vn_lv_kv"] = 1e-120

        refused(zero_outright, unusable)
        # in the zero sequence only
        net = two_units_with_labels()
        for column, value in dict(oltc=False, pt_percent=np.nan, vector_group="YNd", vk0_percent=1e-150, vkr0_percent=0.0, xn_ohm=0.0).items():
            net.trafo.loc[trafo, column] = value
        net.gen.loc[generator, "pg_percent"] = 1e22
        perunit.calc_sc(net, fault="3ph")
        with pytest.raises(perunit.NetworkError) as error:
            perunit.calc_sc(net, fault="1ph")
        assert str(error.value) == unusable
        # in the network of a fault at the generator's bus only
        net = two_units_with_labels()
        net.trafo.loc[trafo, ["oltc", "sn_mva"]] = [True, 1e-200]
        net.gen.loc[generator, "xdss_pu"] = 1e100
        perunit.calc_sc(net, bus=[0, 1, other_bus])
        with pytest.raises(perunit.NetworkError) as error:
            perunit.calc_sc(net, bus=bus)
        assert str(error.value) == named + (
            "that has no usable impedance in the network of a fault at the generator's bus, "
            "where it has no correction factor: check its rated values"
        )

        # a factor that is no number above zero: K_S has (U_nQ / U_rG)^2
        def no_factor(net):
            net.trafo.loc[trafo, "oltc"] = True
            net.gen.loc[generator, "vn_kv"] = 1e200

        refused(no_factor, named + "with which the correction factor of the power station unit is not usable")
        # The transformer that is named. A position is no label here: no
        # transformer is labelled 0 or 1.
        position = [7, 3].index(generator)
        refused(setter("gen", generator, power_station_trafo=position), named + "that does not exist")
        refused(setter("trafo", trafo, power_station_unit=False), named + "whose power_station_unit is not set")
        refused(setter("gen", generator, bus=1), named + "whose low-voltage side is not at the bus of the generator")
        # a third generator, labelled 4, names the same transformer: the one that comes later is refused
        refused(
            lambda net: pp.create_gen(
                net, bus, 10.0, index=4, vn_kv=net.gen.vn_kv[generator], sn_mva=30.0, xdss_pu=0.2, rdss_ohm=0.01, cos_phi=0.8,
                power_station_trafo=trafo,
            ),
            "gen[4].power_station_trafo names a transformer that another generator in service names already",
        )  # fmt: skip
        # the values of the generator and of the transformer
        refused(setter("gen", generator, cos_phi=1.2), f"gen[{generator}].cos_phi has to be between 0 and 1")
        refused(setter("gen", generator, pg_percent=-100.0), f"gen[{generator}].pg_percent has to be a range of the voltage regulation")
        refused(setter("gen", generator, xdss_pu=np.nan), f"gen[{generator}].xdss_pu has no usable value")
        refused(setter("gen", generator, vn_kv=-21.0), f"gen[{generator}].vn_kv has to be positive")
        refused(setter("trafo", trafo, oltc=False, pt_percent=100.0), f"trafo[{trafo}].pt_percent has to be the position of an off-load tap")
        refused(setter("trafo", trafo, vkr_percent=17.0), f"trafo[{trafo}].vkr_percent exceeds vk_percent")
        refused(setter("trafo", trafo, vn_lv_kv=np.nan), f"trafo[{trafo}].vn_lv_kv has no usable value")
        refused(setter("trafo", trafo, vn_hv_kv=0.0), f"trafo[{trafo}].vn_hv_kv has to be positive")
        refused(setter("trafo", trafo, vk_percent=np.nan), f"trafo[{trafo}].vk_percent has no usable value")

    # generators of units at one bus with different rated voltages: the one that comes later is named, by its label
    def at_one_bus(net):
        net.trafo.loc[9, "lv_bus"] = 2
        net.gen.loc[3, "bus"] = 2

    refused(at_one_bus, "gen[3].vn_kv differs from that of another generator of a power station unit at the same bus")

