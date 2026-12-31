"""How zero-sequence current gets to earth, and where it does not flow at all.

The expected values are calculated here, by hand: impedances in ohm at the
voltage of the fault, symmetrical components, current dividers. Where a
second description of the same circuit exists (an opened switch in place of
a bus out of service, an earthing transformer in place of a leg) both have to
give the same.
"""

import itertools
import math
import warnings

import numpy as np
import pandapower as pp
import pytest

import perunit

ROOT3 = math.sqrt(3.0)


def solved(net, bus, fault, **options):
    """``calc_sc`` with branch results and without its warnings: the row of ``res_bus_sc``."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        perunit.calc_sc(net, bus, fault=fault, branch_results=True, **options)
    return net.res_bus_sc.loc[bus]


def fault_state(net, bus, fault):
    """``calc_fault`` with branch results and without its warnings: the row of ``res_bus_fault``."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        perunit.calc_fault(net, bus, fault=fault, branch_results=True)
    return net.res_bus_fault.loc[bus]


def phasor(row, end):
    """``3 I0`` of a row of a table of branches at one of its ends."""
    return row[f"ikss_e_{end}_ka"] * np.exp(1j * np.radians(row[f"ikss_e_{end}_degree"]))


def feeder(net, bus, sk_mva, rx=0.0, x0x=math.inf, r0x0=0.0):
    """An external grid with the same data for the highest and the lowest currents."""
    pp.create_ext_grid(
        net, bus, s_sc_max_mva=sk_mva, rx_max=rx, x0x_max=x0x, r0x0_max=r0x0, s_sc_min_mva=sk_mva, rx_min=rx,
        x0x_min=x0x, r0x0_min=r0x0,
    )  # fmt: skip


def transformer(net, hv, lv, group, shift, sn_mva=10.0, vk=6.0, vkr=0.5, mag0=100.0, share=0.9, **more):
    kv = net.bus.vn_kv
    return pp.create_transformer_from_parameters(
        net, hv, lv, sn_mva=sn_mva, vn_hv_kv=kv[hv], vn_lv_kv=kv[lv], vk_percent=vk, vkr_percent=vkr, pfe_kw=0.0,
        i0_percent=0.0, vector_group=group, shift_degree=shift, vk0_percent=vk, vkr0_percent=vkr,
        mag0_percent=mag0, mag0_rx=0.1, si0_hv_partial=share, **more,
    )  # fmt: skip


def line(net, start, end, km, c0=0.0, **more):
    return pp.create_line_from_parameters(
        net, start, end, km, r_ohm_per_km=0.1, x_ohm_per_km=0.35, c_nf_per_km=0.0, max_i_ka=1.0,
        r0_ohm_per_km=0.3, x0_ohm_per_km=1.2, c0_nf_per_km=c0, endtemp_degree=20.0, **more,
    )  # fmt: skip


def of_100_percent(vk, vkr):
    return complex(vkr, math.sqrt(vk**2 - vkr**2)) / 100.0


def k_t(x_t, c_max=1.1):
    """The correction factor of a transformer (IEC 60909-0:2016, 6.3.3)."""
    return 0.95 * c_max / (1.0 + 0.6 * x_t)


# ------------------------------------------------- windings beside a branch


@pytest.mark.parametrize(
    "group, end, magnetising, share",
    [("YNy", "hv", True, 1.0), ("Yyn", "lv", True, 1.0), ("ZNd", "hv", False, 0.9)],
)
def test_a_bypassed_transformer_shows_the_current_of_its_earthed_star(group, end, magnetising, share):
    # both sides are one bus: in the zero sequence the transformer stands
    # beside the line with the feeder behind it
    net = pp.create_empty_network(sn_mva=100.0)
    a, b, c = (pp.create_bus(net, 20.0) for _ in range(3))
    feeder(net, a, 500.0, rx=0.1, x0x=3.0, r0x0=0.1)
    line(net, a, b, 3.0)
    transformer(net, b, c, group, 0.0)
    pp.create_switch(net, b, c, "b", closed=True)
    fault = solved(net, b, "1ph")

    zk = of_100_percent(6.0, 0.5)
    x_m = 0.06 / math.hypot(1.0, 0.1) * magnetising
    z_trafo = (share * zk * k_t(zk.imag) + complex(0.1 * x_m, x_m)) * 20.0**2 / 10.0
    x_feeder = 1.1 * 20.0**2 / 500.0 / math.hypot(1.0, 0.1)
    z_line = complex(0.1 * 3 * x_feeder, 3 * x_feeder) + 3.0 * complex(0.3, 1.2)
    here, there = net.res_trafo_sc.loc[0], net.res_line_sc.loc[0]
    other = "lv" if end == "hv" else "hv"
    assert here[f"ikss_e_{end}_ka"] == pytest.approx(fault.ikss_e_ka * abs(z_line / (z_line + z_trafo)), rel=1e-9)
    assert here[f"ikss_e_{other}_ka"] == 0.0
    # with the line it makes the current of the fault
    assert abs(phasor(here, end) + phasor(there, "to")) == pytest.approx(fault.ikss_e_ka, rel=1e-9)


GROUPS_AT_ONE_BUS = [
    # the side at the bus in service, the group, its shift, the zero-sequence impedance there in shares of
    # the short-circuit impedance and of the magnetising one, with a share of 0.9 at the high-voltage side
    ("lv", "Dyn", 330.0, 1.0, 0.0),
    ("lv", "Yyn", 0.0, 1.0, 1.0),
    ("lv", "YNyn", 0.0, 0.1, 1.0),
    ("lv", "ZNyn", 330.0, 0.1, 1.0),
    ("hv", "YNd", 330.0, 1.0, 0.0),
    ("hv", "YNy", 0.0, 1.0, 1.0),
    ("hv", "YNyn", 0.0, 0.9, 1.0),
    ("hv", "ZNyn", 330.0, 0.9, 0.0),
]


@pytest.mark.parametrize("dead_kv", [10.0, 35.0])
@pytest.mark.parametrize("side, group, shift, short_circuit, magnetising", GROUPS_AT_ONE_BUS)
def test_an_earthed_star_stays_when_the_bus_at_the_other_winding_is_out_of_service(
    side, group, shift, short_circuit, magnetising, dead_kv
):
    # The delta is closed in itself and the core is where it was, whatever the
    # other bus is; pandapower takes the transformer out of the network.
    def station(way):
        net = pp.create_empty_network(sn_mva=1.0)
        live, dead = pp.create_bus(net, 10.0), pp.create_bus(net, dead_kv)
        feeder(net, live, 200.0, rx=0.1)
        hv, lv = (dead, live) if side == "lv" else (live, dead)
        trafo = transformer(net, hv, lv, group, shift, sn_mva=2.0)
        if way == "bus out of service":
            net.bus.loc[dead, "in_service"] = False
        else:
            pp.create_switch(net, dead, trafo, "t", closed=False)
        return net, live

    zk = of_100_percent(6.0, 0.5)
    x_m = 0.06 / math.hypot(1.0, 0.1)
    z0 = (short_circuit * zk * k_t(zk.imag) + magnetising * complex(0.1 * x_m, x_m)) * 10.0**2 / 2.0
    x1 = 1.1 * 10.0**2 / 200.0 / math.hypot(1.0, 0.1)
    z1 = complex(0.1 * x1, x1)
    by_hand = {
        "1ph": ROOT3 * 1.1 * 10.0 / abs(2 * z1 + z0),
        "2ph-g": ROOT3 * 1.1 * 10.0 * abs(z1) / abs(z1 * z1 + 2 * z1 * z0),
    }
    for fault, expected in by_hand.items():
        found = {}
        for way in ("bus out of service", "opened by a switch"):
            net, bus = station(way)
            result = solved(net, bus, fault)
            assert result.ikss_e_ka == pytest.approx(expected, rel=1e-9), (fault, way)
            assert result.zero_path == 2
            found[way] = net.res_trafo_sc.loc[0]
        out, opened = found.values()
        columns = [column for column in out.index if f"_{side}_" in column]
        assert out[columns].to_numpy() == pytest.approx(opened[columns].to_numpy(), rel=1e-9, abs=1e-9)
        assert out[f"ikss_e_{side}_ka"] == pytest.approx(expected, rel=1e-9)
        assert out.ikss_ka == pytest.approx(expected / 3.0, rel=1e-9)
        # the side without a voltage has no row to be measured at
        assert out[[column for column in out.index if f"_{'hv' if side == 'lv' else 'lv'}_" in column]].isna().all()

    # nothing of it in a fault without earth
    net, bus = station("bus out of service")
    for fault in ("3ph", "2ph"):
        solved(net, bus, fault)
        assert net.res_trafo_sc.isna().all(axis=None)


@pytest.mark.parametrize("group, side", [("Dyn", "lv"), ("YNd", "hv"), ("YNyn", "hv")])
def test_a_fault_from_an_operating_point_has_that_star_too_with_its_tap_changer(group, side):
    def station(way):
        net = pp.create_empty_network(sn_mva=1.0)
        live, dead, far = pp.create_bus(net, 10.0), pp.create_bus(net, 10.0), pp.create_bus(net, 10.0)
        feeder(net, live, 200.0, rx=0.1)
        line(net, live, far, 2.0)
        pp.create_load(net, far, p_mw=1.0, q_mvar=0.3)
        hv, lv = (dead, live) if side == "lv" else (live, dead)
        trafo = transformer(
            net, hv, lv, group, 0.0 if group == "YNyn" else 330.0, sn_mva=2.0, tap_side=side, tap_neutral=0,
            tap_min=-8, tap_max=8, tap_step_percent=1.25, tap_pos=8, tap_changer_type="Ratio",
        )  # fmt: skip
        if way == "bus out of service":
            net.bus.loc[dead, "in_service"] = False
        else:
            pp.create_switch(net, dead, trafo, "t", closed=False)
        return net, live

    for fault in ("1ph", "2ph-g"):
        (out, bus), (opened, _) = station("bus out of service"), station("opened by a switch")
        ours, same = fault_state(out, bus, fault), fault_state(opened, bus, fault)
        assert ours.to_numpy(dtype=float) == pytest.approx(same.to_numpy(dtype=float), rel=1e-9)
        assert ours.zero_path == 2 and ours.ikss_e_ka > 0.1
        columns = [column for column in out.res_trafo_fault if f"_{side}_" in column]
        there = opened.res_trafo_fault.loc[0, columns].to_numpy(dtype=float)
        assert out.res_trafo_fault.loc[0, columns].to_numpy(dtype=float) == pytest.approx(there, rel=1e-8, abs=1e-8)
        # 10 % more turns, 21 % more impedance in ohm
        if group != "YNyn":
            out.trafo.loc[0, "tap_pos"] = 0
            fault_state(out, bus, fault)
            assert ours.ikss_e_ka < 0.95 * out.res_bus_fault.ikss_e_ka[bus]


def test_the_data_of_that_star_are_asked_for_where_it_matters_and_only_there():
    net = pp.create_empty_network(sn_mva=1.0)
    live, dead, island = pp.create_bus(net, 10.0), pp.create_bus(net, 10.0), pp.create_bus(net, 10.0)
    feeder(net, live, 200.0, rx=0.1)
    feeder(net, island, 100.0, rx=0.1, x0x=1.0, r0x0=0.1)
    transformer(net, dead, live, "Dyn", 330.0, sn_mva=2.0)
    net.bus.loc[dead, "in_service"] = False
    for column, message in (("vk0_percent", "vk0_percent"), ("sn_mva", "sn_mva"), ("vk_percent", "vk_percent")):
        bad = pp.pandapowerNet(net)
        bad.trafo.loc[0, column] = math.nan
        for run in (perunit.calc_sc, perunit.calc_fault):
            with pytest.raises(perunit.NetworkError, match=rf"trafo\[0\].*{message}"):
                run(bad, live, fault="1ph")
            # no zero-sequence current, or none that gets there
            run(bad, live, fault="2ph")
            run(bad, island, fault="1ph")
    # a winding without an earthed neutral needs none of them
    net.trafo.loc[0, ["vector_group", "vk0_percent", "sn_mva"]] = ["Dy", math.nan, math.nan]
    assert solved(net, live, "1ph").zero_path == 0


# ------------------------------------------------------ ratios and no earth


def two_in_parallel(ratio, group="YNyny", one_low_voltage_bus=False):
    """Two 110/35/10 kV transformers of 40 MVA in parallel, the high-voltage
    winding of the second with ``ratio`` times the turns; nothing else is earthed."""
    net = pp.create_empty_network(sn_mva=100.0)
    high, medium, low, other = (pp.create_bus(net, kv) for kv in (110.0, 35.0, 10.0, 10.0))
    feeder(net, high, 3000.0)
    for of_the_ratio, at in ((1.0, low), (ratio, low if one_low_voltage_bus else other)):
        pp.create_transformer3w_from_parameters(
            net, high, medium, at, vn_hv_kv=110.0 * of_the_ratio, vn_mv_kv=35.0, vn_lv_kv=10.0, sn_hv_mva=40.0,
            sn_mv_mva=40.0, sn_lv_mva=10.0, vk_hv_percent=10.0, vk_mv_percent=6.0, vk_lv_percent=17.0,
            vkr_hv_percent=0.0, vkr_mv_percent=0.0, vkr_lv_percent=0.0, pfe_kw=0.0, i0_percent=0.0,
            shift_mv_degree=0.0, shift_lv_degree=330.0 if group.endswith("d") else 0.0, vector_group=group,
            vk0_hv_percent=10.0, vk0_mv_percent=6.0, vk0_lv_percent=17.0, vkr0_hv_percent=0.0, vkr0_mv_percent=0.0, vkr0_lv_percent=0.0,
        )  # fmt: skip
    return net, medium


@pytest.mark.parametrize("ratio", [1.005, 1.0125, 1.05, 1.1, 0.9])
@pytest.mark.parametrize("fault", ["1ph", "2ph-g"])
def test_unlike_ratios_in_parallel_send_a_current_through_the_neutrals(ratio, fault):
    # What flows into the two stars at 35 kV comes out of the two at 110 kV,
    # which add up to nothing: that settles the voltage there. With unlike
    # ratios it leaves something at 35 kV, which goes through the neutrals.
    net, bus = two_in_parallel(ratio)
    z = 1j * 0.1 * k_t(0.1) * 35.0**2 / 40.0
    turns = np.array([110.0 / 35.0, 110.0 * ratio / 35.0])
    v_high = (1 / turns).sum() / (1 / turns**2).sum()
    z0 = 1 / ((1 - v_high / turns) / z).sum()
    z_feeder = 1j * 1.1 * 110.0**2 / 3000.0
    y1 = np.array([[1 / z_feeder + (1 / (z * turns**2)).sum(), -(1 / (z * turns)).sum()], [0.0, 2 / z]])
    y1[1, 0] = y1[0, 1]
    z1 = np.linalg.inv(y1)[1, 1]
    by_hand = {
        "1ph": ROOT3 * 1.1 * 35.0 / abs(2 * z1 + z0),
        "2ph-g": ROOT3 * 1.1 * 35.0 * abs(z1) / abs(z1 * z1 + 2 * z1 * z0),
    }[fault]
    result = solved(net, bus, fault)
    assert result.ikss_e_ka == pytest.approx(by_hand, rel=1e-8)
    assert result.zero_path == 2
    # into the four neutrals together goes what comes out of the fault
    into = [phasor(net.res_trafo3w_sc.loc[k], end) for k in (0, 1) for end in ("hv", "mv")]
    assert abs(sum(into)) == pytest.approx(by_hand, rel=1e-6)
    assert abs(into[0] + into[2]) == pytest.approx(0.0, abs=1e-9)
    # a fault from an operating point: without converters it is the method's without the factors c and K_T
    assert fault_state(net, bus, fault).zero_path == 2
    # with their low-voltage windings, which carry nothing, at one bus
    net, bus = two_in_parallel(ratio, one_low_voltage_bus=True)
    assert solved(net, bus, fault).zero_path == 2


def test_equal_ratios_in_parallel_are_no_way_to_earth():
    for ratio in (1.0, 1.0 + 1e-9):
        net, bus = two_in_parallel(ratio)
        result = solved(net, bus, "1ph")
        assert (result.ikss_e_ka, result.zero_path) == (0.0, 0)
        assert math.isinf(result.xk0_ohm)


def with_a_ratio(ratio, z, sn_mva=40.0, turn=0.0, charging=0.0, digits=None):
    """The columns of ``net.impedance`` for a transformer of ``ratio`` times
    its nominal one before the impedance ``z``, in both sequences."""
    y, tap = 1 / z, ratio * np.exp(1j * np.radians(turn))
    there, back = y / np.conj(tap), y / tap
    legs = ((y + charging) / ratio**2 - there, y + charging - back)
    values = {
        "rft": (1 / there).real, "xft": (1 / there).imag, "rtf": (1 / back).real, "xtf": (1 / back).imag,
        "gf": legs[0].real, "bf": legs[0].imag, "gt": legs[1].real, "bt": legs[1].imag,
    }  # fmt: skip
    if digits is not None:
        values = {name: float(f"{value:.{digits - 1}e}") for name, value in values.items()}
    return values


def element_with_a_ratio(net, high, low, values, sn_mva=40.0):
    new = pp.create_impedance(net, high, low, sn_mva=sn_mva, **{f"{name}_pu": value for name, value in values.items()})
    for name, value in values.items():
        net.impedance.loc[new, f"{name}0_pu"] = value


@pytest.mark.parametrize("r", [0.0, 0.004])
def test_the_ratio_of_an_impedance_element_is_no_way_to_earth(r):
    rng = np.random.default_rng(5)
    for ratio in rng.uniform(0.8, 1.25, 25):
        net = pp.create_empty_network(sn_mva=40.0)
        high, low, beside = (pp.create_bus(net, kv) for kv in (110.0, 35.0, 10.0))
        feeder(net, high, 3000.0)
        feeder(net, beside, 200.0, x0x=1.0)
        element_with_a_ratio(net, high, low, with_a_ratio(ratio, complex(r, 0.1)))
        z1 = 1j * 1.1 * 110.0**2 / 3000.0 * (35.0 / 110.0 / ratio) ** 2 + complex(r, 0.1) * 35.0**2 / 40.0
        for fault, expected in (("1ph", 0.0), ("2ph-g", 1.1 * 35.0 / abs(2 * z1))):
            result = solved(net, low, fault)
            assert result.ikss_ka == pytest.approx(expected, rel=1e-9), ratio
            assert (result.ikss_e_ka, result.zero_path) == (0.0, 0)
            assert fault_state(net, low, fault).ikss_e_ka == 0.0
            # and it does not stand in the way of a fault that has nothing to do with it
            assert solved(net, beside, fault).ikss_ka == pytest.approx(1.1 * 10.0 / ROOT3 / (1.1 * 100.0 / 200.0), rel=1e-9)


def test_a_ratio_with_few_digits_is_none_either():
    net = pp.create_empty_network(sn_mva=40.0)
    high, low = (pp.create_bus(net, kv) for kv in (110.0, 35.0))
    feeder(net, high, 3000.0)
    element_with_a_ratio(net, high, low, with_a_ratio(1.0525, complex(0.003, 0.1), digits=8))
    result = solved(net, low, "1ph")
    assert result.zero_path == 0 and result.ikss_e_ka == 0.0


@pytest.mark.parametrize("leg", [1e-3, 1e-6, 1e-9])
def test_the_smallest_leg_of_an_impedance_element_without_a_ratio_is_a_way_to_earth(leg):
    """There is no ratio that it could stand for with few digits: it is the capacitance of a short piece of line."""
    net = pp.create_empty_network(sn_mva=1.0)
    near, far = pp.create_bus(net, 10.0), pp.create_bus(net, 10.0)
    feeder(net, near, 200.0)
    pp.create_impedance(net, near, far, rft_pu=0.0, xft_pu=0.1, sn_mva=100.0)
    for name in ("rft", "xft", "gf", "bf", "gt", "bt"):
        net.impedance[f"{name}0_pu"] = {"xft": 0.3, "bf": leg, "bt": leg}.get(name, 0.0)
    result = solved(net, far, "1ph")
    # per unit of 100 MVA are ohms here: 0.55 of the feeder, 0.1; and the leg at the fault beside 0.3 with the one behind it
    zero = 1 / (1j * leg + 1 / (0.3j + 1 / (1j * leg)))
    ka = 3 * 1.1 * 10.0 / ROOT3 / abs(2 * 0.65j + zero)
    assert result.ikss_ka == pytest.approx(ka, rel=1e-6) and ka > 3e-8
    assert result.zero_path == 1


@pytest.mark.parametrize("ratio, turn", [(1.05, 0.0), (1.0, 5.0), (0.98, -10.0)])
def test_ratios_of_impedance_elements_around_a_loop(ratio, turn):
    # beside one at 1.0 one with another ratio, or with an angle: as two transformers with unlike ratios
    net = pp.create_empty_network(sn_mva=40.0)
    high, low = (pp.create_bus(net, kv) for kv in (110.0, 35.0))
    feeder(net, high, 3000.0)
    for of_the_ratio, of_the_turn in ((1.0, 0.0), (ratio, turn)):
        element_with_a_ratio(net, high, low, with_a_ratio(of_the_ratio, 0.1j, turn=of_the_turn))
    z = 0.1j * 35.0**2 / 40.0
    turns = np.array([110.0 / 35.0, 110.0 * ratio / 35.0 * np.exp(1j * np.radians(turn))])
    # what flows at the high-voltage side adds up to nothing
    v_high = (1 / turns.conj()).sum() / (1 / abs(turns) ** 2).sum()
    z0 = 1 / ((1 - v_high / turns) / z).sum()
    z_feeder = 1j * 1.1 * 110.0**2 / 3000.0
    there, back = -(1 / (z * turns.conj())).sum(), -(1 / (z * turns)).sum()
    z1 = np.linalg.inv(np.array([[1 / z_feeder + (1 / (z * abs(turns) ** 2)).sum(), there], [back, 2 / z]]))[1, 1]
    result = solved(net, low, "1ph")
    assert result.ikss_e_ka == pytest.approx(ROOT3 * 1.1 * 35.0 / abs(2 * z1 + z0), rel=1e-8)
    assert result.zero_path == 2


# ------------------------------------------- what lies to earth, and its name


def test_the_name_of_a_way_to_earth_through_an_impedance_element():
    # 200 MVA without an earthed neutral at 10 kV, an element of 100 MVA, and what it has to earth at its far end
    base = 10.0**2 / 100.0

    def network(values):
        net = pp.create_empty_network(sn_mva=1.0)
        near, far = pp.create_bus(net, 10.0), pp.create_bus(net, 10.0)
        feeder(net, near, 200.0)
        pp.create_impedance(net, near, far, rft_pu=0.0, xft_pu=0.1, sn_mva=100.0)
        for name in ("rft", "xft", "rtf", "xtf", "gf", "bf", "gt", "bt"):
            net.impedance[f"{name}0_pu"] = values.get(name, math.nan if name in ("rtf", "xtf") else 0.0)
        return net, far

    z1 = 1j * (1.1 * 10.0**2 / 200.0 + 0.1 * base)
    # a resistor of 20 ohm, a winding of 2 ohm, a coil of 500 ohm, 1000 nF of cable
    for z_ohm, path in ((20.0, 2), (2.0j, 2), (500.0j, 2), (-1j / (2 * math.pi * 50 * 1e-6), 1)):
        leg = base / complex(z_ohm)
        net, bus = network({"rft": 0.0, "xft": 0.3, "gt": leg.real, "bt": leg.imag})
        result = solved(net, bus, "1ph")
        assert result.zero_path == path, z_ohm
        assert result.ikss_e_ka == pytest.approx(ROOT3 * 1.1 * 10.0 / abs(2 * z1 + z_ohm), rel=1e-9)
        assert fault_state(net, bus, "1ph").zero_path == path, z_ohm
    # behind a ratio, whose own legs are a reactor and a capacitor, the rest of them counts
    for leg, path in ((1e-3j, 1), (-1e-3j, 2), (1e-3 + 0j, 2)):
        net, bus = network(with_a_ratio(1.05, 0.3j, charging=leg))
        assert solved(net, bus, "1ph").zero_path == path, leg
        assert fault_state(net, bus, "1ph").zero_path == path, leg


# ------------------------------------- where no zero-sequence current flows


def behind_a_delta(**line_columns):
    """110 kV with an earthed feeder, a delta winding, and a 20 kV network
    with an earthing transformer and a line behind it."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, kv) for kv in (110.0, 20.0, 20.0)]
    feeder(net, b[0], 3000.0, x0x=3.0)
    transformer(net, b[0], b[1], "YNd", 150.0, sn_mva=25.0, vk=12.0, vkr=0.0)
    line(net, b[1], b[2], 5.0, c0=150.0)
    perunit.create_earthing(net, b[1], x0_ohm=6.0, rn_ohm=20.0)
    for column, value in line_columns.items():
        net.line[column] = value
    return net


@pytest.mark.parametrize("fault", ["1ph", "2ph-g"])
def test_no_neutral_is_displaced_where_the_fault_has_no_part(fault):
    complete = behind_a_delta()
    solved(complete, 0, fault)
    expected = complete.res_bus_v_sc
    assert (expected.loc[1:, "vm_0_pu"] == 0.0).all() and expected.notna().all(axis=None)
    # a value of the line is missing, or nothing at all earths the network behind the delta
    missing = behind_a_delta(x0_ohm_per_km=math.nan)
    isolated = behind_a_delta(c0_nf_per_km=0.0)
    isolated.earthing["closed"] = False
    for net in (missing, isolated):
        for run, table in ((solved, "res_bus_v_sc"), (fault_state, "res_bus_v_fault")):
            run(complete, 0, fault)
            run(net, 0, fault)
            assert len(net[table]) == 3
            assert net[table].to_numpy() == pytest.approx(complete[table].to_numpy(), rel=1e-9, abs=1e-9)
    # in the network of the fault it is, also where nothing but the fault holds the neutral
    isolated.ext_grid[["x0x_max", "x0x_min"]] = math.inf
    isolated.trafo["vector_group"] = "Yd"
    solved(isolated, 0, fault)
    assert isolated.res_bus_v_sc.vm_0_pu[0] == pytest.approx(1.1 if fault == "1ph" else 0.55, rel=1e-9)
    assert (isolated.res_bus_v_sc.loc[1:, "vm_0_pu"] == 0.0).all()


@pytest.mark.parametrize("r_fault_ohm", [0.0, 8.0])
@pytest.mark.parametrize("fault", ["1ph", "2ph-g"])
def test_in_a_network_that_nothing_earths_the_fault_holds_the_neutral(fault, r_fault_ohm):
    """No current flows to earth, and the voltages to earth are known all the
    same: a faulted line has that of the earth, and the others have against it
    what they have against the faulted line. Capacitances too small to matter
    make the same of it, wherever no delta winding lies between."""

    def network(c0):
        net = pp.create_empty_network(sn_mva=40.0)
        b = [pp.create_bus(net, kv) for kv in (110.0, 35.0, 35.0, 10.0, 0.4)]
        feeder(net, b[0], 3000.0, rx=0.1, x0x=3.0, r0x0=0.1)
        transformer(net, b[0], b[1], "YNd", 330.0, sn_mva=40.0, vk=10.0)
        line(net, b[1], b[2], 10.0, c0=c0)
        # lets the zero sequence through, off its nominal ratio, and lines exchanged
        element_with_a_ratio(net, b[2], b[3], with_a_ratio(0.96, complex(0.004, 0.1), turn=180.0))
        transformer(net, b[3], b[4], "Dyn", 150.0, sn_mva=1.0)
        return net

    alone, almost = network(0.0), network(1e-5)
    options = {"fault": fault, "branch_results": True, "r_fault_ohm": r_fault_ohm}
    for run, table, before in ((perunit.calc_sc, "res_bus_v_sc", 1.1), (perunit.calc_fault, "res_bus_v_fault", 1.0)):
        for bus in (2, 3):
            for net in (alone, almost):
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    run(net, bus, **options)
            ours, expected = alone[table], almost[table]
            assert ours.notna().all(axis=None) and list(ours.vm_0_pu > 0.0) == [False, True, True, True, False]
            magnitudes = [column for column in ours if column.startswith("vm_")]
            assert ours[magnitudes].to_numpy() == pytest.approx(expected[magnitudes].to_numpy(), rel=1e-5, abs=1e-5)
            for x in "abc012":
                v, w = (n[f"vm_{x}_pu"] * np.exp(1j * np.radians(n[f"va_{x}_degree"])) for n in (ours, expected))
                assert v.to_numpy() == pytest.approx(w.to_numpy(), rel=1e-5, abs=1e-5), (run, bus, x)
            if r_fault_ohm == 0.0:
                # at the fault, by hand
                before_kv = 1.0 if run is perunit.calc_sc else alone.res_bus.vm_pu[bus]
                lines = (0.0, ROOT3, ROOT3) if fault == "1ph" else (1.5, 0.0, 0.0)
                v = ours.loc[bus, ["vm_a_pu", "vm_b_pu", "vm_c_pu"]].to_numpy()
                assert v == pytest.approx(np.array(lines) * before * before_kv, rel=1e-3, abs=1e-9)


def a_line_and_an_impedance(of_voltages, of_currents=1.0):
    """20 kV that nothing earths, over a line and an impedance element beside it, of 3 + j9 and of 1.2 + j4 ohm in the zero
    sequence, and another line behind them. No current goes through the element where the voltage at its near end is
    ``of_voltages`` times that at the far one; otherwise what comes out there is ``of_currents`` times what goes in."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, kv) for kv in (110.0, 20.0, 20.0, 20.0)]
    feeder(net, b[0], 3000.0, rx=0.1, x0x=3.0, r0x0=0.1)
    transformer(net, b[0], b[1], "YNd", 330.0, sn_mva=40.0, vk=10.0)
    line(net, b[1], b[2], 7.5)
    net.line[["r0_ohm_per_km", "x0_ohm_per_km"]] = 0.4, 1.2
    y = 1 / complex(0.03, 0.1)
    there, back = of_voltages * y, of_currents * y
    legs = y - there, of_voltages * of_currents * y - back
    pp.create_impedance(net, b[1], b[2], 0.01, 0.05, 10.0)
    for end, through in (("ft", there), ("tf", back)):
        net.impedance[[f"r{end}0_pu", f"x{end}0_pu"]] = (1 / through).real, (1 / through).imag
    for side, leg in zip("ft", legs):
        net.impedance[[f"g{side}0_pu", f"b{side}0_pu"]] = leg.real, leg.imag
    line(net, b[2], b[3], 5.0)
    return net


@pytest.mark.parametrize("fault", ["1ph", "2ph-g"])
@pytest.mark.parametrize("ratio", [1.05, 0.9 * np.exp(0.1j)])
@pytest.mark.parametrize("bus", [1, 2, 3])
def test_a_current_circulates_where_the_neutral_is_displaced_by_more_in_one_branch_than_beside_it(bus, ratio, fault):
    """What goes into the impedance element comes out of it, so nothing returns the current of the fault. The voltage that
    the fault sets drives one around it and the line all the same. Both were calculated as if there were none."""
    net = a_line_and_an_impedance(ratio)
    for run, end, before in ((solved, "sc", 1.1), (fault_state, "fault", None)):
        result = run(net, bus, fault)
        assert (result.ikss_e_ka, result.zero_path) == (0.0, 0) and (result.ikss_ka == 0.0) == (fault == "1ph")
        if end == "sc":
            assert (result.rk0_ohm, result.xk0_ohm) == (math.inf, math.inf)
        # by hand: around the two in ohm, and by how much the near end is further off than the far one
        z, beside = complex(3.0, 9.0), complex(1.2, 4.0)
        near = 1.0 + (ratio - 1.0) * z / (z + beside)
        volts, lines = net[f"res_bus_v_{end}"], net[f"res_line_{end}"]
        v0 = volts.vm_0_pu * np.exp(1j * np.radians(volts.va_0_degree))
        # with two lines joined to earth the three sequences have one voltage there, half of what there was
        before = before or net.res_bus.vm_pu[bus]
        assert abs(v0[bus]) == pytest.approx(before * (1.0 if fault == "1ph" else 0.5), rel=2e-9)
        assert v0[bus] == pytest.approx(-before if (fault, end) == ("1ph", "sc") else v0[bus], rel=1e-9)
        assert v0[1] / v0[3] == pytest.approx(near, rel=1e-9) and v0[2] == pytest.approx(v0[3], rel=1e-9) and v0[0] == 0.0
        around = 3.0 * v0[3] * (ratio - 1.0) / (z + beside) * 20.0 / ROOT3
        assert phasor(lines.loc[0], "from") == pytest.approx(around, rel=1e-8) and abs(around) > 0.03
        assert phasor(lines.loc[0], "to") == pytest.approx(-around, rel=1e-8)
        assert (lines.loc[1, ["ikss_e_from_ka", "ikss_e_to_ka"]] == 0.0).all()


@pytest.mark.parametrize("fault", ["1ph", "2ph-g"])
def test_what_circulates_there_is_what_does_beside_a_reactor_that_takes_next_to_nothing(fault):
    """100 megohms to earth leave a tenth of a milliampere for the fault, and a network that is like any other. With
    converters, whose current raises the voltage that the fault sets, and faults at several buses at once."""
    networks = [a_line_and_an_impedance(1.05), a_line_and_an_impedance(1.05)]
    perunit.create_earthing(networks[1], 3, x0_ohm=1e8)
    for net in networks:
        pp.create_sgen(net, 3, 4.0, 1.0, sn_mva=5.0, k=1.2, current_source=True, rx=0.1, generator_type="current_source")
        perunit.create_converter(net, 0, control="grid_following", k=1.2, k_factor=2.0)
        pp.create_load(net, 2, 3.0, 1.0)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            perunit.calc_sc(net, [2, 3], fault=fault, ip=True, ith=True, ib=True, tmin_s=0.1)
    ours, expected = (net.res_bus_sc for net in networks)
    if fault == "1ph":
        assert (ours[[name for name in ours if name.endswith("_ka")]] == 0.0).all(axis=None)
    same = [name for name in ours if name[:3] not in ("rk0", "xk0", "zer") and name != "ikss_e_ka"]
    assert ours[same].to_numpy() == pytest.approx(expected[same].to_numpy(), rel=1e-6, abs=1e-6)
    for run, end in ((solved, "sc"), (fault_state, "fault")):
        for net in networks:
            run(net, 3, fault, **({"ip": True, "ith": True} if end == "sc" else {}))
        for table in (f"res_bus_v_{end}", f"res_line_{end}", f"res_trafo_{end}", f"res_ext_grid_{end}", f"res_sgen_{end}"):
            ours, expected = (net[table] for net in networks)
            size = [name for name in ours if "degree" not in name]
            assert ours[size].notna().all(axis=None), table
            assert ours[size].to_numpy() == pytest.approx(expected[size].to_numpy(), rel=1e-6, abs=1e-6), table
        assert net[f"res_line_{end}"].ikss_e_from_ka[0] > 0.05


def test_a_joint_of_next_to_no_impedance_changes_nothing_of_what_circulates():
    """No earthed neutral, and the matrix of the zero sequence is singular: beside a microohm rounding is all it has to earth."""
    net = a_line_and_an_impedance(1.05)
    behind = pp.create_bus(net, 20.0)
    line(net, 3, behind, 1e-6)
    for run, end in ((solved, "sc"), (fault_state, "fault")):
        around = []
        for bus in (3, behind):
            run(net, bus, "1ph")
            around.append([net[f"res_line_{end}"].ikss_e_from_ka[0], *net[f"res_bus_v_{end}"].vm_0_pu])
        assert around[0] == pytest.approx(around[1], rel=1e-12) and around[0][0] > 0.12


def test_a_fault_where_no_displacement_reaches_is_limited_by_nothing():
    """With this ratio the line and the element beside it leave the near end without a voltage, whatever there is at the far
    one. A fault to earth needs one there. It had 1e15 p.u. at the far end, or was refused, as rounding would have it."""
    net = a_line_and_an_impedance(-complex(1.2, 4.0) / complex(3.0, 9.0))
    line(net, 3, pp.create_bus(net, 20.0), 1e-6)
    for run in (solved, fault_state):
        for fault in ("1ph", "2ph-g"):
            with pytest.raises(perunit.SolverError, match=r"nothing limits the currents of a fault at bus 1\b.*cancel"):
                run(net, 1, fault)
    # elsewhere it is one like any other, also beside a microohm, which was "as good as zero"
    solved(net, 2, "1ph")
    assert net.res_bus_v_sc.vm_0_pu.to_numpy() == pytest.approx([0.0, 0.0, 1.1, 1.1, 1.1], abs=1e-9)


def test_what_circulates_is_as_little_known_as_the_voltage_that_drives_it():
    """Behind a converter without a negative sequence a line-to-earth fault sets the sum of two voltages. The current was
    given as 0."""
    net = a_line_and_an_impedance(1.05)
    net.trafo["vector_group"], net.trafo["shift_degree"] = "Yd", 330.0
    perunit.create_converter(net, 0, "ext_grid", control="grid_forming", sn_mva=20.0, k=1.5, x1_pu=0.1)
    assert fault_state(net, 3, "1ph").ikss_ka == 0.0
    assert net.res_bus_v_fault.loc[1:, ["vm_0_pu", "vm_2_pu"]].isna().all(axis=None)
    around = ["ikss_ka", "ikss_a_from_ka", "ikss_e_from_ka", "ikss_e_to_ka", "ikss_e_from_degree"]
    assert net.res_line_fault.loc[0, around].isna().all() and net.res_line_fault.ikss_2_from_ka[0] == 0.0
    assert (net.res_line_fault.loc[1, around] == 0.0).all() and net.res_trafo_fault.ikss_ka[0] == 0.0
    # with a second line joined to the first one both are known
    assert fault_state(net, 3, "2ph-g").ikss_ka == 0.0
    assert net.res_line_fault.ikss_e_from_ka[0] > 0.05 and net.res_bus_v_fault.notna().all(axis=None)


BAD_ROWS = {
    "x0_ohm": (math.nan, "x0_ohm"),
    "rn_ohm": (-1.0, "rn_ohm"),
    "xn_ohm": (math.inf, "xn_ohm"),
}


@pytest.mark.parametrize("column", BAD_ROWS)
@pytest.mark.parametrize("where", ["behind the delta", "in another network"])
def test_a_row_of_earthing_without_a_value_matters_where_the_current_gets(column, where):
    def network():
        net = behind_a_delta()
        other = pp.create_bus(net, 10.0)
        feeder(net, other, 300.0)
        # rows that are complete before and after the one that is not
        perunit.create_earthing(net, 0, x0_ohm=40.0)
        perunit.create_earthing(net, 1 if where == "behind the delta" else other, x0_ohm=6.0, rn_ohm=10.0)
        perunit.create_earthing(net, 0, x0_ohm=50.0)
        return net, 1 if where == "behind the delta" else other

    value, named = BAD_ROWS[column]
    net, at = network()
    net.earthing.loc[2, column] = value
    good, _ = network()
    for fault in ("1ph", "2ph-g", "2ph"):
        expected = solved(good, 0, fault)
        assert solved(net, 0, fault).to_numpy() == pytest.approx(expected.to_numpy(), rel=1e-12)
        # every row of the table: those of the fault, and no current in the others
        assert net.res_earthing_sc.to_numpy() == pytest.approx(good.res_earthing_sc.to_numpy(), rel=1e-9)
        fault_state(good, 0, fault)
        fault_state(net, 0, fault)
        assert net.res_earthing_fault.to_numpy() == pytest.approx(good.res_earthing_fault.to_numpy(), rel=1e-9)
        assert len(net.res_earthing_fault) == 4 and net.res_earthing_fault.notna().all(axis=None)
    for run in (perunit.calc_sc, perunit.calc_fault):
        with pytest.raises(perunit.NetworkError, match=rf"earthing\[2\]\.{named}"):
            run(net, at, fault="1ph")
        run(net, at, fault="2ph")


def test_the_neutral_of_three_windings_without_a_value_matters_there_only():
    net, medium = two_in_parallel(1.0, group="YNynd")
    beside = pp.create_bus(net, 10.0)
    feeder(net, beside, 200.0, x0x=1.0)
    perunit.create_earthing(net, 0, "trafo3w", side="hv", rn_ohm=5.0)
    perunit.create_earthing(net, 1, "trafo3w", side="mv", rn_ohm=5.0)
    net.earthing.loc[1, "rn_ohm"] = math.nan
    assert solved(net, beside, "1ph").ikss_ka == pytest.approx(1.1 * 10.0 / ROOT3 / (1.1 * 100.0 / 200.0), rel=1e-9)
    fault_state(net, beside, "1ph")
    for run in (perunit.calc_sc, perunit.calc_fault):
        with pytest.raises(perunit.NetworkError, match=r"earthing\[1\]\.rn_ohm"):
            run(net, medium, fault="1ph")
    # a neutral that its vector group does not have
    net.earthing.loc[1, ["rn_ohm", "side"]] = [5.0, "lv"]
    net.earthing.loc[1, "vn_kv"] = 10.0
    solved(net, beside, "1ph")
    with pytest.raises(perunit.NetworkError, match=r"earthing\[1\]\.side"):
        perunit.calc_sc(net, medium, fault="1ph")


# ------------------------------------------------------- one neutral of several


NOT_TURNED = ("YNyn", "YNy", "Yyn", "ZNd")


def around_a_transformer(group, beside, rows):
    """A 20 kV grid, a 110/20 kV transformer that is two units with a resistor
    at their neutrals, as one row or as two, and what is at 110 kV."""
    net = pp.create_empty_network(sn_mva=100.0)
    high, low = pp.create_bus(net, 20.0 if beside == "a line to the other side" else 110.0), pp.create_bus(net, 20.0)
    feeder(net, low, 500.0, rx=0.1, x0x=1.0, r0x0=0.1)
    shift = 0.0 if group in NOT_TURNED else 30.0
    for _ in range(rows):
        t = transformer(net, high, low, group, shift, 25.0, 10.0, share=0.5, parallel=3 - rows, rn_ohm=40.0)
        if beside == "the switch at 110 kV is open":
            pp.create_switch(net, high, t, "t", closed=False)
    far = pp.create_bus(net, 110.0)
    if beside in ("a line without capacitance", "a cable"):
        line(net, high, far, 10.0, c0=200.0 if beside == "a cable" else 0.0)
    if beside == "a line to the other side":
        line(net, high, low, 10.0)
    if beside == "another grid":
        feeder(net, high, 800.0, rx=0.1, x0x=2.0, r0x0=0.1)
    if beside == "a bus out of service":
        net.bus.loc[high, "in_service"] = False
    return net, high, low


@pytest.mark.parametrize("solve, table", [(perunit.calc_sc, "res_bus_sc"), (perunit.calc_fault, "res_bus_fault")])
@pytest.mark.parametrize(
    "beside",
    [
        "nothing", "the switch at 110 kV is open", "a line without capacitance", "a cable", "another grid", "a bus out of service",
        "a line to the other side",
    ],
)  # fmt: skip
@pytest.mark.parametrize("group", ["YNd", "Dyn", "YNyn", "YNy", "Yyn", "ZNyn", "ZNd"])
def test_a_shared_neutral_is_warned_about_where_it_matters(group, beside, solve, table):
    """The impedance of a row with ``parallel=2`` is one for both units: right
    or wrong, that matters exactly where two rows of their own give something
    else."""
    if beside == "a line to the other side" and group not in NOT_TURNED:
        pytest.skip("a loop with an angle")
    seen = set()
    for bus, fault in itertools.product((0, 1), ("1ph", "2ph", "2ph-g")):
        if bus == 0 and beside in ("the switch at 110 kV is open", "a bus out of service"):
            continue
        ikss_ka, told = [], []
        for rows in (1, 2):
            net, *_ = around_a_transformer(group, beside, rows)
            with warnings.catch_warnings(record=True) as said:
                warnings.simplefilter("always")
                solve(net, bus, fault=fault)
            ikss_ka.append(net[table].ikss_ka[bus])
            told.append(any("one impedance for all of their neutrals" in str(w.message) for w in said))
        matters = abs(ikss_ka[0] - ikss_ka[1]) > 1e-9 * ikss_ka[0]
        assert told == [matters, False], (bus, fault, ikss_ka)
        seen.add(matters)
    assert False in seen  # a line-to-line fault at least


def test_the_core_that_is_left_out_can_take_from_the_current():
    """The core of three windings without a delta is a coil from the neutral to
    earth: what it adds to the current of an earthed network it takes from the
    capacitive current of an isolated one, and more than that if it is small."""
    ways = {}
    for x0x, km, x_core in ((1.0, 20.0, 3000.0), (math.inf, 20.0, 3000.0), (math.inf, 20.0, 180.0)):
        amperes = []
        for core in (None, x_core):
            net = pp.create_empty_network(sn_mva=100.0)
            b = [pp.create_bus(net, kv) for kv in (110.0, 35.0, 10.0, 110.0)]
            feeder(net, b[0], 3000.0, rx=0.1, x0x=x0x, r0x0=0.1 if x0x == 1.0 else 0.0)
            line(net, b[0], b[3], km, c0=200.0)
            pp.create_transformer3w_from_parameters(
                net, *b[:3], 110.0, 35.0, 10.0, 40.0, 40.0, 20.0, 10.5, 6.5, 17.5, 0.3, 0.3, 0.3, 0.0, 0.0,
                vector_group="YNyy", vk0_hv_percent=10.5, vk0_mv_percent=6.5, vk0_lv_percent=17.5,
                vkr0_hv_percent=0.3, vkr0_mv_percent=0.3, vkr0_lv_percent=0.3,
            )  # fmt: skip
            if core:
                perunit.create_earthing(net, b[0], x0_ohm=core)
            with pytest.warns(UserWarning, match=r"too low where the network is earthed otherwise.*either way"):
                perunit.calc_sc(net, b[0], fault="1ph")
            amperes.append(1e3 * net.res_bus_sc.ikss_e_ka[b[0]])
        ways[x0x, x_core] = amperes[1] > amperes[0]
    assert ways == {(1.0, 3000.0): True, (math.inf, 3000.0): False, (math.inf, 180.0): True}


# ------------------------------------------------- impedances that cancel


def at_one_bus(z0_ohm, r=0.0, zq=1.0, kv=10.0):
    """A feeder of ``zq (r + 1j)`` ohm that carries no zero-sequence current, and
    what ``net.earthing`` has there: ``z0_ohm``."""
    net = pp.create_empty_network(sn_mva=100.0)
    bus = pp.create_bus(net, kv)
    feeder(net, bus, 1.1 * kv**2 / (zq * math.hypot(1.0, r)), rx=r)
    perunit.create_earthing(net, bus, r0_ohm=z0_ohm.real, x0_ohm=z0_ohm.imag)
    return net, bus


def lines_by_hand(kind, e, z1, z2, z0):
    """``ikss_a_ka``, ``ikss_b_ka``, ``ikss_c_ka`` and ``ikss_e_ka`` from the three sequences,
    over the one denominator that stays finite where ``z2 + z0`` is nothing."""
    if kind == "1ph":
        i0 = i1 = i2 = e / (z1 + z2 + z0)
    else:
        both = z1 * z2 + z0 * (z1 + z2)
        i0, i1, i2 = -e * z2 / both, e * (z2 + z0) / both, -e * z0 / both
    a = np.exp(2j * np.pi / 3)
    return [abs(i0 + i1 + i2), abs(i0 + a**2 * i1 + a * i2), abs(i0 + a * i1 + a**2 * i2), 3 * abs(i0)]


@pytest.mark.parametrize("state, c", [(solved, 1.1), (fault_state, 1.0)])
@pytest.mark.parametrize("r", [0.0, 0.1])
@pytest.mark.parametrize("x0", [-0.9, -1.0, -1.1])
def test_negative_and_zero_sequence_may_cancel_in_a_fault_of_two_lines_to_earth(x0, r, state, c):
    """``Z2 + Z0 = 0``: the current has no way through the two in parallel,
    and what the fault carries is finite all the same."""
    net, bus = at_one_bus(complex(-r, x0), r)
    if r:
        net.earthing["r0_ohm"] = 0.0  # no resistance is negative; then nothing cancels wholly
    z0 = complex(0.0, x0)
    z = complex(r, 1.0)
    row = state(net, bus, "2ph-g")
    by_hand = lines_by_hand("2ph-g", c * 10.0 / ROOT3, z, z, z0)
    found = [row[f"ikss_{line}_ka"] for line in "abce"]
    np.testing.assert_allclose(found, by_hand, rtol=1e-9, atol=1e-9)


@pytest.mark.parametrize("solve, table", [(perunit.calc_sc, "res_bus_sc"), (perunit.calc_fault, "res_bus_fault")])
@pytest.mark.parametrize("fault", ["1ph", "2ph-g", "3ph", "2ph"])
def test_a_fault_that_nothing_limits_is_an_error_with_its_bus(fault, solve, table):
    """Reactances that cancel: not 4e16 kA or NaN, whichever way the last digit
    was rounded."""

    def resonant(detuned):
        if fault in ("1ph", "2ph-g"):  # Z1 = Z2 = j1 ohm
            net, bus = at_one_bus(complex(0.0, {"1ph": -2.0, "2ph-g": -0.5}[fault] * detuned))
            return net, bus, 0.0
        net, bus = at_one_bus(1j)  # and behind it a capacitor in series: -j1 ohm at its end
        end = pp.create_bus(net, 10.0)
        pp.create_impedance(net, bus, end, rft_pu=0.0, xft_pu=-2.0 * detuned, sn_mva=100.0)
        return net, end, 1.0

    for detuned in (1.0, 1.0 + 1e-14, 1.0 - 3e-13):
        net, bus, x_fault = resonant(detuned)
        with pytest.raises(perunit.SolverError, match=rf"nothing limits.*bus {bus}\b.*cancel"):
            solve(net, bus, fault=fault, x_fault_ohm=x_fault)
    # beside it the current is what the rest of the impedance lets through
    net, bus, x_fault = resonant(1.0 + 1e-4)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        solve(net, bus, fault=fault, x_fault_ohm=x_fault)
    assert 1e4 < net[table].ikss_ka[bus] < 2e5


def with_a_tuned_coil(km, tuned=1.0, r0_ohm_per_km=0.0):
    """A cable without losses at a 20 kV busbar and a coil there that
    compensates exactly what it charges, and a 10 kV grid of its own; with the
    reactance of the coil."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, kv) for kv in (20.0, 20.0, 10.0)]
    feeder(net, b[0], 300.0, rx=0.1)
    feeder(net, b[2], 200.0, rx=0.1, x0x=1.0, r0x0=0.1)
    pp.create_line_from_parameters(
        net, b[0], b[1], km, 0.1, 0.1, 250.0, 1.0, r0_ohm_per_km=r0_ohm_per_km, x0_ohm_per_km=0.4,
        c0_nf_per_km=250.0, endtemp_degree=20.0,
    )  # fmt: skip
    half = 2j * math.pi * 50 * 250e-9 * km / 2
    xn = tuned / (3 * (half + 1 / (0.4j * km + 1 / half)).imag)  # a pi section, open at its far end
    perunit.create_earthing(net, b[0], x0_ohm=0.0, xn_ohm=xn)
    return net, b, xn


@pytest.mark.parametrize("state, c, earthed", [(solved, 1.1, "res_earthing_sc"), (fault_state, 1.0, "res_earthing_fault")])
def test_a_coil_tuned_exactly_leaves_no_current_for_the_fault(state, c, earthed):
    """Without any resistance nothing is left for the fault, whatever rounding
    makes of the matrix; the coil carries the voltage of the neutral."""
    lengths = np.round(np.linspace(0.7, 29.0, 60), 4)
    calculated = 0
    for km in lengths:
        net, b, xn = with_a_tuned_coil(km)
        neutral = c * 20.0 / ROOT3
        for bus, fault in ((b[0], "1ph"), (b[0], "2ph-g"), (b[1], "1ph"), (b[2], "1ph")):
            row = state(net, bus, fault)
            coil = net[earthed].ikss_e_ka.iloc[0]
            if bus == b[2]:  # nothing of it is in the other grid
                assert row.ikss_ka == pytest.approx(c / 1.1 * 200.0 / ROOT3 / 10.0, rel=1e-9)
                assert coil == 0.0
                continue
            assert row.ikss_e_ka < 1e-9 * neutral / xn + 1e-12
            if fault == "1ph" and bus == b[0]:
                assert coil == pytest.approx(neutral / xn, rel=1e-9)
            calculated += 1
    assert calculated == 3 * len(lengths)


def with_joints(ohm, joints, km, residual=None):
    """110 kV: a feeder, ``joints`` in a row of ``ohm`` each, closed switches for none, and ``km`` of
    overhead line. The neutral is isolated or has a coil that leaves the share ``residual`` of what the
    line charges, half of it in phase."""
    net = pp.create_empty_network(sn_mva=100.0)
    first = end = pp.create_bus(net, 110.0)
    feeder(net, first, 3000.0, rx=0.1)
    for _ in range(joints):
        start, end = end, pp.create_bus(net, 110.0)
        if ohm is None:
            pp.create_switch(net, start, end, "b")
        else:
            pp.create_line_from_parameters(
                net, start, end, 1.0, ohm / 10.0, ohm, 0.0, 1.0, r0_ohm_per_km=ohm / 10.0, x0_ohm_per_km=ohm,
                c0_nf_per_km=0.0, endtemp_degree=20.0,
            )  # fmt: skip
    line(net, end, pp.create_bus(net, 110.0), km, c0=5.0)
    if residual is not None:
        x_coil = 1.0 / (3.0 * 100.0 * math.pi * km * 5e-9)
        perunit.create_earthing(net, first, x0_ohm=0.0, rn_ohm=residual / 2 * x_coil, xn_ohm=x_coil * (1.0 + residual))
    return net, first


@pytest.mark.parametrize("fault", ["1ph", "2ph-g"])
@pytest.mark.parametrize("km, residual", [(5.0, None), (100.0, 0.05), (100.0, 0.005)])
def test_joints_do_no_harm_where_next_to_nothing_goes_to_earth(km, residual, fault):
    """Beside 1e-6 ohm the matrix holds what the lines have to earth to a few digits only,
    and where little of that is left by a coil the rounding of many joints is not small beside it."""
    for joints in (1, 10, 100):
        net, bus = with_joints(None, joints, km, residual)
        right = solved(net, bus, fault).copy()
        assert 0 < right.ikss_e_ka < 0.02
        for ohm in (1e-5, 1e-6):
            net, bus = with_joints(ohm, joints, km, residual)
            row = solved(net, bus, fault)
            # their own impedance counts, by as much more as the coil leaves less
            own = 0.02 * joints * ohm
            assert [row.ikss_ka, row.ikss_e_ka] == pytest.approx([right.ikss_ka, right.ikss_e_ka], rel=own)
            z0, expected = (complex(row.rk0_ohm, row.xk0_ohm) for row in (row, right))
            assert abs(z0 - expected) < own * abs(expected)


def with_joints_of_a_kind(ohm, charged_nf, ratio):
    """110 kV with an isolated neutral: a feeder, three joints of ``ohm`` that charge themselves, or have
    a ratio, and 5 km of overhead line."""
    net = pp.create_empty_network(sn_mva=100.0)
    first = end = pp.create_bus(net, 110.0)
    feeder(net, first, 3000.0, rx=0.1)
    for _ in range(3):
        start, end = end, pp.create_bus(net, 110.0)
        if ratio is None:
            pp.create_line_from_parameters(
                net, start, end, 1.0, ohm / 10.0, ohm, charged_nf, 1.0, r0_ohm_per_km=ohm / 10.0, x0_ohm_per_km=ohm,
                c0_nf_per_km=charged_nf, endtemp_degree=20.0,
            )  # fmt: skip
            continue
        # an impedance behind an ideal transformer, as an impedance element with what it has to earth
        z = ratio * complex(ohm / 10.0, ohm) / 121.0
        leg = [(1.0 / ratio - 1.0) / z, (ratio - 1.0) / z]
        there = dict(rft_pu=z.real, xft_pu=z.imag, gf_pu=leg[0].real, bf_pu=leg[0].imag, gt_pu=leg[1].real, bt_pu=leg[1].imag)
        pp.create_impedance(net, start, end, sn_mva=100.0, **there, **{k.replace("_", "0_"): x for k, x in there.items()})
    line(net, end, pp.create_bus(net, 110.0), 5.0, c0=5.0)
    return net, first


@pytest.mark.parametrize("charged_nf, ratio", [(5.0, None), (0.3, None), (0.0, 1.05), (0.0, 1.0123), (0.0, 0.97)])
def test_a_joint_that_charges_or_has_a_ratio_is_right_or_refused(charged_nf, ratio):
    """What a joint has to earth by itself was read off the matrix, which holds a few digits of it,
    and what one with a ratio leaves to earth is a difference that double precision does not hold."""
    net, bus = with_joints_of_a_kind(1e-3, charged_nf, ratio)
    right = solved(net, bus, "1ph").ikss_e_ka
    refused = []
    for ohm in (1e-5, 1e-6, 3e-7, 1e-7, 3e-8, 1e-8, 5e-9, 3e-9, 1e-9, 1e-10):
        net, bus = with_joints_of_a_kind(ohm, charged_nf, ratio)
        try:
            found = solved(net, bus, "1ph").ikss_e_ka
        except perunit.SolverError as error:
            assert "as good as zero" in str(error)
            refused.append(ohm)
        else:
            assert not refused
            assert found == pytest.approx(right, rel=1e-6 if ratio is None else 1e-3)
    # in use are such of 1e-6 ohm
    assert refused and refused[0] < 1e-6


@pytest.mark.parametrize("ohm", [1e-3, 1e-6, 3e-7, 1e-7])
def test_a_joint_does_not_untune_a_coil(ohm):
    for km in (0.7, 5.0, 23.0):
        net, b, xn = with_a_tuned_coil(km)
        end = pp.create_bus(net, 20.0)
        pp.create_line_from_parameters(
            net, b[0], end, 1.0, 0.0, ohm, 0.0, 1.0, r0_ohm_per_km=0.0, x0_ohm_per_km=ohm, c0_nf_per_km=0.0,
        )  # fmt: skip
        carried = 1.1 * 20.0 / ROOT3 / xn
        for bus in (b[0], end):
            row = solved(net, bus, "1ph")
            assert row.ikss_e_ka < 1e-3 * carried
            assert net.res_earthing_sc.ikss_e_ka.iloc[0] == pytest.approx(carried, rel=1e-3)


@pytest.mark.parametrize("fault", ["3ph", "1ph"])
def test_an_impedance_as_good_as_zero_harms_the_faults_that_see_it(fault):
    """Those of its own part of the network, and of the zero sequence its own part of that."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, kv) for kv in (380.0, 110.0, 110.0, 110.0, 20.0, 20.0, 20.0)]
    feeder(net, b[0], 20000.0, rx=0.1, x0x=1.0, r0x0=0.1)
    transformer(net, b[0], b[1], "YNd", 330.0, sn_mva=200.0, vk=12.0, vkr=0.3)
    feeder(net, b[4], 300.0, rx=0.1, x0x=1.0, r0x0=0.1)
    right = solved(net, b[0], fault).ikss_ka
    line(net, b[1], b[2], 5.0, c0=5.0)
    line(net, b[4], b[5], 5.0, c0=5.0)
    # behind the delta, where a fault of the 380 kV drives nothing in the zero sequence
    nothing = dict(r_ohm_per_km=0.0, r0_ohm_per_km=0.0, c_nf_per_km=0.0, c0_nf_per_km=0.0, max_i_ka=1.0)
    pp.create_line_from_parameters(net, b[2], b[3], 1.0, x_ohm_per_km=0.1, x0_ohm_per_km=1e-10, **nothing)
    # and in a network of its own
    pp.create_line_from_parameters(net, b[5], b[6], 1.0, x_ohm_per_km=1e-14, x0_ohm_per_km=1e-14, **nothing)
    assert solved(net, b[0], fault).ikss_ka == pytest.approx(right, rel=1e-12)
    for bus in b[1:4]:
        if fault == "3ph":
            assert solved(net, bus, fault).ikss_ka > 1.0
        else:
            with pytest.raises(perunit.SolverError, match=rf"bus ({b[2]}|{b[3]})\b is as good as zero|bus ({b[2]}|{b[3]})\b"):
                solved(net, bus, fault)
    for bus in b[4:]:
        with pytest.raises(perunit.SolverError, match=rf"an impedance at bus ({b[5]}|{b[6]}) is as good as zero"):
            solved(net, bus, fault)


def test_what_cancels_in_the_network_is_not_said_to_lack_a_source():
    """Two impedances in parallel whose admittances cancel: nothing determines
    the voltage behind them, although the feeder is connected."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, 20.0) for _ in range(2)]
    feeder(net, b[0], 300.0, rx=0.1)
    for x in (0.1, -0.1):
        pp.create_impedance(net, *b, rft_pu=0.0, xft_pu=x, sn_mva=100.0)
    with pytest.raises(perunit.SolverError) as raised:
        perunit.calc_sc(net, b[1])
    assert f"nothing determines the voltage at bus {b[1]} during it" in str(raised.value)
    assert "no source feeds that part of the network, or its impedances cancel" in str(raised.value)
