"""How the tables of a network are read: what is missing, misspelt or of
another kind is named, and nothing takes a value in silence that changes
the result."""

import copy
import warnings

import numpy as np
import pandapower as pp
import pandas as pd
import pytest

import perunit

warnings.filterwarnings("ignore")


def everything():
    """A small network with one row in every table perunit reads."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 20.0, 20.0, 10.0)]
    pp.create_ext_grid(
        net, b[0], s_sc_max_mva=3000.0, rx_max=0.1, s_sc_min_mva=2000.0, rx_min=0.1,
        x0x_max=1.0, r0x0_max=0.1, x0x_min=1.0, r0x0_min=0.1,
    )  # fmt: skip
    pp.create_transformer(net, b[0], b[1], "25 MVA 110/20 kV")
    pp.create_transformer3w(net, b[0], b[2], b[3], "63/25/38 MVA 110/20/10 kV")
    pp.create_line(net, b[1], b[2], 5.0, "NA2XS2Y 1x240 RM/25 12/20 kV")
    pp.create_impedance(net, b[1], b[2], rft_pu=0.1, xft_pu=0.5, sn_mva=10.0)
    pp.create_switch(net, b[1], 0, et="l", closed=True)
    pp.create_load(net, b[2], 1.0, 0.2)
    pp.create_sgen(net, b[2], 1.0, 0.0, sn_mva=1.0, k=1.2)
    pp.create_gen(net, b[3], 1.0, vm_pu=1.0, sn_mva=5.0, vn_kv=10.5, xdss_pu=0.2, rdss_ohm=0.1, cos_phi=0.8)
    pp.create_shunt(net, b[2], 0.5)
    pp.create_ward(net, b[2], 0.1, 0.1, 0.1, 0.1)
    pp.create_xward(net, b[2], 0.1, 0.1, 0.1, 0.1, 0.1, 0.5, 1.0)
    pp.create_storage(net, b[2], 0.5, 1.0)
    pp.create_motor(
        net, b[2], 0.5, 0.9, efficiency_percent=95.0, efficiency_n_percent=95.0, cos_phi_n=0.9, lrc_pu=5.0, rx=0.1, vn_kv=20.0
    )  # fmt: skip
    pp.create_dcline(net, b[2], b[3], 0.0, 0.0, 0.0, 1.0, 1.0, in_service=False)
    perunit.create_earthing(net, b[2], r0_ohm=0.5, x0_ohm=6.0, rn_ohm=20.0)
    return net


def every_way_to_calculate():
    return (perunit.runpp, perunit.rundcpp, perunit.calc_sc, lambda net: perunit.calc_sc(net, 1, fault="1ph"))


FLAGS = [
    (table, column, row.default)
    for table, columns in perunit.schema().items()
    for column, row in columns.iterrows()
    if row.kind == "bool"
]


def test_the_schema_names_tables_columns_and_defaults():
    schema = perunit.schema()
    assert list(schema["earthing"].columns) == ["kind", "required", "default"]
    assert schema["earthing"].loc["element", "required"] and schema["earthing"].loc["closed", "default"] is True
    assert schema["trafo"].loc["tap_dependency_table", "default"] is False
    assert schema["load"].loc["scaling", "default"] == 1.0 and schema["load"].loc["name", "default"] is None
    assert len(FLAGS) > 20 and {"earthing", "switch", "bus"} <= {table for table, _, _ in FLAGS}


@pytest.mark.parametrize("missing", [np.nan, None, pd.NA], ids=["nan", "none", "na"])
@pytest.mark.parametrize(("table", "column", "default"), FLAGS, ids=lambda value: str(value))
def test_a_flag_without_a_value_counts_only_if_it_means_off(table, column, default, missing):
    net = everything()
    if table not in net or not len(net[table]):
        pytest.skip("a table of characteristics")
    net[table][column] = pd.Series([missing] * len(net[table]), index=net[table].index, dtype=object)
    label = net[table].index[0]
    for calculate in every_way_to_calculate():
        if default is False:
            other = copy.deepcopy(net)
            other[table][column] = False
            assert_same_outcome(net, other, calculate)
        else:
            with pytest.raises(perunit.NetworkError, match=rf"^{table}\[{label}\]\.{column} has no value$"):
                calculate(copy.deepcopy(net))


def assert_same_outcome(net, other, calculate):
    results = []
    for each in (net, other):
        each = copy.deepcopy(each)
        try:
            calculate(each)
        except perunit.NetworkError as error:
            results.append(str(error))
        else:
            results.append({name: each[name] for name in each if name.startswith("res_") and len(each[name])})
    if isinstance(results[0], str) or isinstance(results[1], str):
        assert results[0] == results[1]
        return
    assert results[0].keys() == results[1].keys() and results[0]
    for name in results[0]:
        pd.testing.assert_frame_equal(results[0][name], results[1][name])


def test_a_flag_is_true_or_false_also_as_a_number():
    net = everything()
    expected = copy.deepcopy(net)
    perunit.runpp(expected)
    net.switch["closed"] = [1.0]
    perunit.runpp(net)
    pd.testing.assert_frame_equal(net.res_bus, expected.res_bus)
    for number in (0.5, 2, -1):
        net.switch["closed"] = [number]
        with pytest.raises(perunit.NetworkError, match=rf"switch\[0\]\.closed is {number}"):
            perunit.runpp(net)


# --- net.earthing, which no other program checks ---------------------------------


def station(**earthing):
    """110/35 kV, YNd11, two feeders of 10 km and an earthing transformer of
    0.5 + j6 ohm with 50.5 ohm at the 35 kV bus."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 35.0, 35.0, 35.0)]
    pp.create_ext_grid(net, b[0], s_sc_max_mva=3000.0, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1)
    pp.create_transformer_from_parameters(
        net, b[0], b[1], sn_mva=50.0, vn_hv_kv=110.0, vn_lv_kv=35.0, vk_percent=10.5, vkr_percent=0.4,
        pfe_kw=0.0, i0_percent=0.0, shift_degree=330.0, vector_group="YNd11", vk0_percent=10.5,
        vkr0_percent=0.4, mag0_percent=100.0, mag0_rx=0.0, si0_hv_partial=0.5,
    )  # fmt: skip
    for end in b[2:]:
        pp.create_line_from_parameters(
            net, b[1], end, 10.0, r_ohm_per_km=0.1, x_ohm_per_km=0.12, c_nf_per_km=200.0, max_i_ka=0.5,
            r0_ohm_per_km=0.4, x0_ohm_per_km=0.4, c0_nf_per_km=200.0,
        )  # fmt: skip
    values = dict(r0_ohm=0.5, x0_ohm=6.0, rn_ohm=50.5) | earthing
    assert perunit.create_earthing(net, b[1], **values) == 0
    return net


def earth_fault_ka(net, bus=1):
    net = copy.deepcopy(net)
    perunit.calc_sc(net, bus, fault="1ph")
    return net.res_bus_sc.ikss_ka[bus]


def test_an_earthing_is_created_as_it_is_read():
    net = station()
    row = net.earthing.loc[0]
    assert row.element_type == "bus" and row.element == 1 and row.vn_kv == 35.0
    assert row.closed and row.in_service
    assert net.earthing.dtypes["element"] == np.int64
    assert net.earthing.dtypes["closed"] == bool and net.earthing.dtypes["in_service"] == bool
    # the resistor limits the current: c Un / sqrt(3) over 50.5 ohm and a sixth of j6 + 0.5 per phase
    limited = earth_fault_ka(net)
    assert 0.38 < limited < 0.45
    assert earth_fault_ka(station(closed=False)) < 0.3 * limited
    # a second row keeps the types; one written by hand may leave columns out
    assert perunit.create_earthing(net, 2, r0_ohm=0.5, x0_ohm=6.0, rn_ohm=50.5, in_service=False, name="T2") == 1
    assert list(net.earthing.in_service) == [True, False] and net.earthing.closed.dtype == bool
    assert earth_fault_ka(net) == limited
    net["earthing"] = pd.DataFrame({"element_type": ["bus"], "element": [1], "x0_ohm": [6.0]}, index=[7])
    assert perunit.create_earthing(net, 2, x0_ohm=6.0, index=3) == 3
    assert list(net.earthing.index) == [7, 3] and list(net.earthing.closed) == [True, True]
    assert perunit.create_earthing(net, 2, x0_ohm=6.0) == 8


def test_an_earthing_that_cannot_be_is_refused_where_it_is_created():
    net = station()
    before = net.earthing.copy()
    with pytest.raises(ValueError, match="no bus 9"):
        perunit.create_earthing(net, 9, x0_ohm=6.0)
    with pytest.raises(ValueError, match="no gen 1"):
        perunit.create_earthing(net, 1, "gen", x0_ohm=6.0)
    with pytest.raises(ValueError, match='"bus" or "gen"'):
        perunit.create_earthing(net, 1, "trafo", x0_ohm=6.0)
    with pytest.raises(ValueError, match="earthing 0 exists"):
        perunit.create_earthing(net, 1, x0_ohm=6.0, index=0)
    with pytest.raises(ValueError, match="x0_ohm"):
        perunit.create_earthing(net, 1, x0_ohm=np.nan)
    with pytest.raises(TypeError):
        perunit.create_earthing(net, 1, x0_ohms=6.0)
    pd.testing.assert_frame_equal(net.earthing, before)


@pytest.mark.parametrize(("right", "wrong"), [("rn_ohm", "rn_ohms"), ("closed", "close"), ("in_service", "inservice")])
def test_a_misspelt_column_of_earthing_is_refused(right, wrong):
    # pandapower does not read this table: nobody else would notice, and
    # without rn_ohm the current is eight times as high
    net = station()
    net["earthing"] = net.earthing.rename(columns={right: wrong})
    for calculate in every_way_to_calculate():
        with pytest.raises(perunit.NetworkError, match=rf"net\.earthing.*'{wrong}'.*{right}"):
            calculate(copy.deepcopy(net))


def test_an_earthing_notices_that_its_bus_has_moved():
    # pandapower's toolbox does not know the table: the row keeps the number
    net = station()
    expected = earth_fault_ka(net, 3)
    lookup = pp.toolbox.create_continuous_bus_index(net, start=1)
    with pytest.raises(perunit.NetworkError, match=r"earthing\[0\]\.vn_kv .*renumbered"):
        earth_fault_ka(net, lookup[3])
    # the repair the documentation names
    at_buses = net.earthing.element_type == "bus"
    net.earthing.loc[at_buses, "element"] = net.earthing.element[at_buses].map(lookup)
    assert earth_fault_ka(net, lookup[3]) == expected
    # after a merge the rows of the second network name buses of the first
    merged, lookup = pp.toolbox.merge_nets(station(), station(rn_ohm=20.0), validate=False, return_net2_reindex_lookup=True)
    assert earth_fault_ka(merged, 3) != expected
    rows = list(lookup["earthing"].values())
    merged.earthing.loc[rows, "element"] = merged.earthing.element[rows].map(lookup["bus"])
    assert earth_fault_ka(merged, 3) == pytest.approx(expected, rel=1e-12)
    assert earth_fault_ka(merged, lookup["bus"][3]) == pytest.approx(earth_fault_ka(station(rn_ohm=20.0), 3), rel=1e-12)
    # without the column nothing is checked
    net = station()
    net.earthing = net.earthing.drop(columns="vn_kv")
    assert earth_fault_ka(net, 3) == expected


# --- results of an earlier call --------------------------------------------------


def test_no_table_of_pandapowers_fault_stays():
    import pandapower.shortcircuit as sc

    net = everything()
    net.dcline.drop(net.dcline.index, inplace=True)
    sc.calc_sc(net, bus=1, branch_results=True)
    assert len(net.res_switch_sc) == 1
    perunit.calc_sc(net, bus=1)
    assert net.res_switch_sc.empty and len(net.res_bus_sc) == 1
    sc.calc_sc(net, bus=1, branch_results=True)
    net.line["length_km"] = np.nan
    with pytest.raises(perunit.NetworkError):
        perunit.calc_sc(net, bus=1)
    assert net.res_switch_sc.empty and net.res_bus_sc.empty


def test_an_isolated_neutral_that_a_json_file_loses_is_asked_for():
    net = station()
    net.ext_grid["x0x_max"] = np.inf
    # the feeder's neutral is isolated: only the YNd transformer earths 110 kV
    assert 0 < earth_fault_ka(net, 0) < earth_fault_ka(station(), 0)
    loaded = pp.from_json_string(pp.to_json(net))
    assert loaded.earthing.equals(net.earthing)
    with pytest.raises(perunit.NetworkError, match=r"ext_grid\[0\]\.x0x_max has no value; an infinite one .* JSON"):
        earth_fault_ka(loaded, 0)
    loaded.ext_grid["x0x_max"] = np.inf
    assert earth_fault_ka(loaded, 0) == earth_fault_ka(net, 0)
