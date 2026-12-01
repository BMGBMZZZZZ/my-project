"""A network of IEC TR 60909-4 against values that do not come from pandapower's code.

The network and the expected values below are taken from pandapower's test
suite: ``pandapower/test/shortcircuit/test_iec60909_4.py`` at commit
fe517927858f8ffb8ef28db5a15f1a175f57dbbd (pandapower 3.5.6; SHA-256 of the
file b3d84b681b14824942b13ed36ab0be3586f1b6566d85676a45c03a0c0ee14c48),
function ``iec_60909_4_small`` and test
``test_iec_60909_4_3ph_small_without_gen``. That file is
Copyright (c) 2016-2026 by University of Kassel and Fraunhofer Institute for
Energy Economics and Energy System Technology (IEE), Kassel, and is used
under the BSD 3-Clause License in ``LICENSE-pandapower.txt`` beside this
file. Ported, not copied line by line: the zero-sequence data, which
perunit does not read, is left out, and the generator with its unit
transformer is left out as the upstream test removes the generator.

The network is the meshed high-voltage test network of IEC TR 60909-4
(two feeders, two three-winding transformers, four 110 kV lines) without
its power station units. The expected values are, by the names upstream
gives them (``ikss_pf``, ``ip_pf``), those of PowerFactory. They are a check
that is independent of pandapower's short-circuit code; they are not the
figures of the technical report itself, which was not at hand.
"""

import numpy as np
import pandapower as pp
import pytest

import perunit


def high_voltage_network():
    net = pp.create_empty_network(sn_mva=6)
    b1, b2, b3, b5 = (pp.create_bus(net, vn_kv) for vn_kv in (380.0, 110.0, 110.0, 110.0))
    b8, h, hg2 = (pp.create_bus(net, vn_kv) for vn_kv in (30.0, 30.0, 10.0))
    pp.create_ext_grid(net, b1, s_sc_max_mva=38 * 380 * np.sqrt(3), rx_max=0.1)
    pp.create_ext_grid(net, b5, s_sc_max_mva=16 * 110 * np.sqrt(3), rx_max=0.1)
    # the unit transformer, without its generator: a branch to a bus nothing feeds
    pp.create_transformer_from_parameters(
        net, b3, hg2, sn_mva=100, pfe_kw=0, i0_percent=0, vn_hv_kv=120.0, vn_lv_kv=10.5, vk_percent=12, vkr_percent=0.5, shift_degree=5
    )  # fmt: skip
    for low in (h, b8):
        pp.create_transformer3w_from_parameters(
            net, hv_bus=b1, mv_bus=b2, lv_bus=low, vn_hv_kv=400, vn_mv_kv=120, vn_lv_kv=30,
            sn_hv_mva=350, sn_mv_mva=350, sn_lv_mva=50, pfe_kw=0, i0_percent=0,
            vk_hv_percent=21, vkr_hv_percent=0.26, vk_mv_percent=7, vkr_mv_percent=0.16, vk_lv_percent=10.0, vkr_lv_percent=0.16,
        )  # fmt: skip
    for name, a, b, km, r, x in (("L1", b2, b3, 20, 0.12, 0.39), ("L3a", b2, b5, 5, 0.12, 0.39), ("L3b", b2, b5, 5, 0.12, 0.39), ("L4", b5, b3, 10, 0.096, 0.388)):
        pp.create_line_from_parameters(net, a, b, name=name, length_km=km, r_ohm_per_km=r, x_ohm_per_km=x, c_nf_per_km=0, max_i_ka=1)
    return net


def test_initial_and_peak_currents_at_the_five_buses_of_the_meshed_network():
    net = high_voltage_network()
    perunit.calc_sc(net, case="max", ip=True, tk_s=0.1, kappa_method="C")
    ikss_ka = [40.3390, 28.4130, 14.2095, 28.7195, 13.4191]
    ip_ka = [99.7374, 72.6580, 32.1954, 72.1443, 36.5036]
    # given to four decimals; upstream compares with an absolute tolerance of 1e-3
    assert net.res_bus_sc.ikss_ka.to_numpy()[:5] == pytest.approx(ikss_ka, abs=1.5e-4)
    assert net.res_bus_sc.ip_ka.to_numpy()[:5] == pytest.approx(ip_ka, abs=1.5e-4)
