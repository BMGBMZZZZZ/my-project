"""How the tables of a network are read: what is missing, misspelt or of
another kind is named, and nothing takes a value in silence that changes
the result."""

import copy
import inspect
import textwrap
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
    net.trafo3w["shift_mv_degree"] = 150.0  # as the transformer it is in parallel with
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


@pytest.mark.parametrize("table", ["load", "sgen", "gen", "storage", "motor", "shunt", "ward", "xward", "trafo", "trafo3w", "impedance", "switch", "dcline"])
def test_a_table_that_is_not_there_is_an_empty_one(table):
    net = pp.create_empty_network(sn_mva=10.0)
    b = [pp.create_bus(net, 20.0) for _ in range(2)]
    pp.create_ext_grid(net, b[0], s_sc_max_mva=200.0, rx_max=0.1)
    pp.create_line(net, *b, 5.0, "NA2XS2Y 1x240 RM/25 12/20 kV")
    if table != "load":
        pp.create_load(net, b[1], 3.0, 1.0)
    without = copy.deepcopy(net)
    del without[table]
    for calculate in (perunit.runpp, perunit.rundcpp, lambda net: perunit.calc_sc(net, b[1], branch_results=True)):
        calculate(net)
        calculate(without)
        assert without.converged
        for name in ("res_bus", "res_line", "res_ext_grid", "res_load", "res_bus_sc", "res_line_sc"):
            if name in net:
                pd.testing.assert_frame_equal(without[name], net[name])


def test_whatever_ends_a_run_leaves_no_result_of_an_earlier_one(monkeypatch):
    for calculate, table in ((perunit.runpp, "res_bus"), (perunit.rundcpp, "res_bus"), (perunit.calc_sc, "res_bus_sc")):
        for error in (KeyError, KeyboardInterrupt):
            net = everything()
            net.dcline.drop(net.dcline.index, inplace=True)
            calculate(net)
            assert not net[table].dropna(how="all").empty

            def fail(*_):
                raise error("while the results are written")

            with monkeypatch.context() as broken:
                broken.setattr(perunit._network, "_write", fail)
                with pytest.raises(error):
                    calculate(net)
            assert net[table].dropna(how="all").empty
            assert table != "res_bus" or not net.converged


@pytest.mark.parametrize(
    ("table", "column", "value"),
    [
        ("load", "p_mw", True), ("load", "p_mw", np.bool_(False)), ("load", "bus", True), ("load", "p_mw", 1.0 + 2.0j),
        ("load", "p_mw", np.complex128(6.0)), ("earthing", "element", True), ("line", "parallel", True),
    ],
)  # fmt: skip
def test_a_flag_or_a_complex_number_is_no_number(table, column, value):
    net = everything()
    net[table][column] = pd.Series([value] * len(net[table]), index=net[table].index, dtype=object)
    for calculate in every_way_to_calculate():
        with pytest.raises(perunit.NetworkError, match=rf"^{table}\[0\]\.{column} is .*, not a number$"):
            calculate(copy.deepcopy(net))
    if isinstance(value, (complex, np.complexfloating)):
        net[table][column] = net[table][column].astype(complex)
        with pytest.raises(perunit.NetworkError, match=rf"^column {table}\.{column} holds complex128, not numbers$"):
            perunit.runpp(net)


def test_a_name_does_not_end_a_run():
    net = everything()
    expected = copy.deepcopy(net)
    perunit.runpp(expected)
    net.load["name"] = pd.Series([["a", "list"]], dtype=object)
    net.line["name"] = pd.Series([np.array([1, 2])], dtype=object)
    net.bus["name"] = pd.Series(["Umspannwerk S\udcfcd", 7, None, np.nan], dtype=object)  # Latin-1 read as UTF-8
    perunit.runpp(net)
    pd.testing.assert_frame_equal(net.res_bus, expected.res_bus)


@pytest.mark.parametrize("value", [["hv"], np.array([1, 2]), 5, "h\udcfcv"], ids=["list", "array", "number", "half a character"])
def test_what_is_no_word_for_anything_is_named_by_its_cell(value):
    refused = {
        ("trafo", "tap_side"), ("trafo", "tap_changer_type"), ("trafo", "tap2_side"), ("sgen", "generator_type"), ("switch", "et"),
        ("trafo3w", "tap_side"), ("trafo3w", "tap_changer_type"), ("trafo3w", "loss_side"), ("earthing", "element_type"), ("earthing", "side"),
    }  # fmt: skip
    refused_in_a_fault_to_earth = {("trafo", "vector_group"), ("trafo3w", "vector_group")}
    for table, columns in perunit.schema().items():
        for column in columns.index[columns.kind == "text"].difference(["name"]):
            net = everything()
            if not len(net.get(table, ())):
                continue
            net.line["r0_ohm_per_km"], net.line["x0_ohm_per_km"], net.line["c0_nf_per_km"] = 1.0, 1.0, 10.0
            net.impedance["rft0_pu"], net.impedance["xft0_pu"], net.impedance["rtf0_pu"], net.impedance["xtf0_pu"] = 0.1, 0.5, 0.1, 0.5
            net[table][column] = pd.Series([value] + [None] * (len(net[table]) - 1), index=net[table].index, dtype=object)
            said = []
            for calculate in every_way_to_calculate():
                try:
                    calculate(copy.deepcopy(net))
                except perunit.NetworkError as error:
                    said.append(str(error))
            named = [message for message in said if message.startswith(f"{table}[0].{column} ")]
            assert bool(named) == ((table, column) in refused | refused_in_a_fault_to_earth), (table, column, said)


def test_a_large_label_is_an_integer_in_every_type_of_column():
    large = 2**61
    for dtype in (np.int64, np.uint64, "Int64", object):
        net = pp.create_empty_network()
        pp.create_buses(net, 2, 20.0, index=[1, large])
        pp.create_ext_grid(net, 1)
        pp.create_line(net, 1, large, 5.0, "NA2XS2Y 1x240 RM/25 12/20 kV")
        pp.create_load(net, large, 3.0, 1.0)
        # pandapower's own columns hold 32 bits
        net.line["to_bus"], net.load["bus"] = pd.Series([large], dtype=np.int64), pd.Series([large], dtype=dtype)
        perunit.runpp(net)
        assert net.res_line.p_to_mw[0] == pytest.approx(-3.0, abs=1e-8)
    # a float of that size stands for several integers
    net.load["bus"] = net.load.bus.astype(float)
    with pytest.raises(perunit.NetworkError, match=r"load\[0\]\.bus is .*, not an integer"):
        perunit.runpp(net)
    net.load["bus"] = pd.Series([2**63], dtype=np.uint64)
    with pytest.raises(perunit.NetworkError, match=r"load\[0\]\.bus is 9223372036854775808, "):
        perunit.runpp(net)


@pytest.mark.parametrize("vn_kv", [0.0, -20.0, np.nan, np.inf])
@pytest.mark.parametrize("branch", ["line", "impedance", "switch"])
@pytest.mark.parametrize("turned", [False, True])
def test_the_bus_at_either_end_of_a_branch_needs_a_nominal_voltage(branch, vn_kv, turned):
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, 20.0) for _ in range(3)]
    pp.create_ext_grid(net, b[0], s_sc_max_mva=500.0, rx_max=0.1)
    pp.create_line_from_parameters(net, b[0], b[1], 1.0, 0.1, 0.1, 0.0, 1.0)
    ends = (b[2], b[1]) if turned else (b[1], b[2])
    if branch == "line":
        pp.create_line_from_parameters(net, *ends, 1.0, 0.1, 0.1, 0.0, 1.0)
    elif branch == "impedance":
        pp.create_impedance(net, *ends, 0.1, 0.1, 100.0)
    else:
        pp.create_switch(net, *ends, et="b", z_ohm=0.1)
    net.bus.loc[b[2], "vn_kv"] = vn_kv
    for calculate in (perunit.runpp, perunit.rundcpp, perunit.calc_sc):
        with pytest.raises(perunit.NetworkError, match=r"^bus\[2\]\.vn_kv has to be a positive voltage$"):
            calculate(copy.deepcopy(net))
    # nothing is asked of a bus that takes no part; a line stays, open at that end, and the tables hold its current there
    net.bus.loc[b[2], "in_service"] = False
    for calculate in (perunit.runpp, perunit.rundcpp, perunit.calc_sc):
        if branch == "line":
            with pytest.raises(perunit.NetworkError, match=r"^bus\[2\]\.vn_kv has to be a positive voltage$"):
                calculate(copy.deepcopy(net))
        else:
            calculate(copy.deepcopy(net))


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


def test_the_reactance_of_an_earthing_is_never_taken_as_zero():
    """One left out would make the current of an earth fault too high without
    a word: that of this generator, with 1 ohm at its neutral, by 14.5 %."""
    net = pp.create_empty_network()
    bus = pp.create_bus(net, 10.0)
    pp.create_gen(net, bus, 1.0, slack=True, sn_mva=10.0, vn_kv=10.5, xdss_pu=0.15, rdss_ohm=0.08, cos_phi=0.8)
    for element_type, whose in (("gen", "the generator"), ("bus", "the earthing transformer")):
        with pytest.raises(ValueError, match=f"x0_ohm has to be given: the zero-sequence reactance per phase of {whose}"):
            perunit.create_earthing(net, 0, element_type, rn_ohm=1.0)
    assert "earthing" not in net
    ka = {}
    for x0_ohm in (0.9, 0.0):  # zero, if somebody says so
        net.pop("earthing", None)
        perunit.create_earthing(net, 0, "gen", x0_ohm=x0_ohm, rn_ohm=1.0)
        ka[x0_ohm] = earth_fault_ka(net, bus)
    assert ka[0.0] / ka[0.9] == pytest.approx(1.145, abs=1e-3)
    # rows written by hand
    for left_out in (net.earthing.drop(columns="x0_ohm"), net.earthing.assign(x0_ohm=np.nan)):
        net["earthing"] = left_out
        for function in (perunit.calc_sc, perunit.calc_fault):
            with pytest.raises(perunit.NetworkError, match=r"earthing\[0\]\.x0_ohm has no usable value"):
                function(net, bus, fault="1ph")
            function(net, bus, fault="3ph")
        # one that is not in effect needs none
        net["earthing"] = left_out.assign(closed=False)
        perunit.calc_sc(net, bus, fault="1ph")


@pytest.mark.parametrize("calculate", [perunit.calc_sc, perunit.calc_fault])
def test_a_machine_without_a_zero_sequence_reactance_is_worth_a_word(calculate):
    """``create_earthing`` used to fill in 0 for what was not given, and files that were written then have it still. A
    resistance beside it does not make it one that a machine has."""
    net = pp.create_empty_network()
    a, b, c = (pp.create_bus(net, 10.0) for _ in range(3))
    pp.create_gen(net, a, 1.0, slack=True, sn_mva=10.0, vn_kv=10.5, xdss_pu=0.15, rdss_ohm=0.08, cos_phi=0.8)
    pp.create_transformer_from_parameters(
        net, a, b, 10.0, 10.0, 10.0, 0.3, 6.0, 0.0, 0.0, shift_degree=0.0, vector_group="Dd0",
        vk0_percent=6.0, vkr0_percent=0.3, mag0_percent=100.0, mag0_rx=0.0, si0_hv_partial=0.9,
    )  # fmt: skip
    perunit.create_earthing(net, 0, "gen", x0_ohm=0.0, rn_ohm=1.0)
    perunit.create_earthing(net, b, x0_ohm=0.0, rn_ohm=5.0)

    def told(bus, fault):
        with warnings.catch_warnings(record=True) as record:
            warnings.simplefilter("always")
            calculate(net, bus, fault=fault)
        return [text for text in (str(warning.message) for warning in record) if "x0_ohm" in text]

    for r0_ohm in (0.0, 1e-6, 0.08):
        net.earthing.loc[0, "r0_ohm"] = r0_ohm
        for fault in ("1ph", "2ph-g"):
            (message,) = told(a, fault)
            assert message.startswith("earthing[0]: the zero-sequence reactance of the generator itself is given as zero (x0_ohm)")
            # where its zero sequence plays no part, and for the earthing
            # transformer there, whose coil or resistor may be all there is to it
            assert told(b, fault) == []
    assert told(a, "2ph") == told(a, "3ph") == []
    net.earthing.loc[0, "closed"] = False
    assert told(a, "1ph") == []
    net.earthing.loc[0, ["closed", "x0_ohm"]] = [True, 0.9]
    assert told(a, "1ph") == []


def test_an_earthing_that_cannot_be_is_refused_where_it_is_created():
    net = station()
    before = net.earthing.copy()
    with pytest.raises(ValueError, match="no bus 9"):
        perunit.create_earthing(net, 9, x0_ohm=6.0)
    with pytest.raises(ValueError, match="no gen 1"):
        perunit.create_earthing(net, 1, "gen", x0_ohm=6.0)
    with pytest.raises(ValueError, match='"bus", "gen" or "trafo3w"'):
        perunit.create_earthing(net, 1, "trafo", x0_ohm=6.0)
    with pytest.raises(ValueError, match="earthing 0 exists"):
        perunit.create_earthing(net, 1, x0_ohm=6.0, index=0)
    with pytest.raises(ValueError, match="x0_ohm"):
        perunit.create_earthing(net, 1, x0_ohm=np.nan)
    with pytest.raises(TypeError):
        perunit.create_earthing(net, 1, x0_ohms=6.0)
    # what is not a number, not a flag or not a label: bool("no") is True
    for column, value in (
        ("x0_ohm", "6"), ("rn_ohm", None), ("x0_ohm", True), ("closed", "no"), ("closed", np.nan), ("in_service", None),
        ("in_service", 1), ("index", 3.5), ("index", "3"), ("index", True),
    ):  # fmt: skip
        with pytest.raises(ValueError, match=f"^{column} has to be"):
            perunit.create_earthing(net, 1, **({"x0_ohm": 6.0} | {column: value}))
    pp.create_gen(net, 1, 1.0, sn_mva=5.0, vn_kv=35.0, xdss_pu=0.2, rdss_ohm=0.1, cos_phi=0.8)
    net.gen["bus"] = 44
    with pytest.raises(ValueError, match="bus 44 of gen 0 does not exist"):
        perunit.create_earthing(net, 0, "gen", x0_ohm=6.0)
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


@pytest.mark.parametrize("collide", ["both", "buses", "rows", "none"])
def test_a_merge_as_the_documentation_has_it(collide):
    """The lines of the docstring, run: ``merge_nets`` returns new labels only for the tables in which some collide."""
    net1, net2 = station(), station(rn_ohm=20.0)
    # an earthed generator behind the station, for a row that names no bus
    for net in (net1, net2):
        gen = pp.create_gen(net, 2, 1.0, sn_mva=5.0, vn_kv=35.0, xdss_pu=0.2, rdss_ohm=0.1, cos_phi=0.8)
        perunit.create_earthing(net, gen, "gen", x0_ohm=30.0, rn_ohm=100.0)
    expected = [[earth_fault_ka(net, bus) for bus in (1, 2, 3)] for net in (net1, net2)]
    if collide in ("rows", "none"):
        pp.toolbox.reindex_buses(net2, {bus: bus + 100 for bus in net2.bus.index})
        net2.earthing.loc[net2.earthing.element_type == "bus", "element"] += 100
        net2.gen.index += 40
        net2.earthing.loc[net2.earthing.element_type == "gen", "element"] += 40
    if collide in ("buses", "none"):
        net2.earthing.index = [70, 50]
    text = inspect.getdoc(perunit.create_earthing).split("the first::\n")[1].split("\n\n``vn_kv``")[0]
    assert "merge_nets" in text and "lookup" in text
    space = {"net1": net1, "net2": net2, "pandapower": pp}
    exec(textwrap.dedent(text).replace("merge_nets(net1, net2, ", "merge_nets(net1, net2, validate=False, "), space)
    merged, lookup = space["net"], space["lookup"]
    assert ("bus" in lookup, "earthing" in lookup) == (collide in ("both", "buses"), collide in ("both", "rows"))
    assert len(merged.earthing) == 4
    of_net2 = [lookup.get("bus", {}).get(bus, bus) for bus in net2.bus.index]
    assert len(merged.bus) == 2 * len(of_net2)
    found = [[earth_fault_ka(merged, bus) for bus in buses] for buses in ((1, 2, 3), of_net2[1:4])]
    assert found == [pytest.approx(row, rel=1e-9) for row in expected]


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


# --- characteristic tables ------------------------------------------------------


def bank():
    """A capacitor bank whose table gives -6 Mvar at step 3."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, 20.0), pp.create_bus(net, 20.0)]
    pp.create_ext_grid(net, b[0])
    pp.create_line_from_parameters(net, *b, 10.0, 0.16, 0.12, 0.0, 1.0)
    pp.create_load(net, b[1], 8.0, 6.0)
    pp.create_shunt(net, b[1], q_mvar=-2.0, step=3, max_step=3)
    net["shunt_characteristic_table"] = pd.DataFrame(
        {"id_characteristic": [0, 0, 0], "step": [1, 2, 3], "q_mvar": [-2.0, -4.0, -6.0], "p_mw": [0.0, 0.0, 0.0]}
    )
    net.shunt["step_dependency_table"] = True
    net.shunt["id_characteristic_table"] = pd.Series([0], dtype="Int64")
    return net


def test_the_table_of_a_shunt_is_read_like_that_of_a_transformer():
    net = bank()
    theirs = copy.deepcopy(net)
    perunit.runpp(net)
    pp.runpp(theirs)
    assert net.res_bus.vm_pu[1] == pytest.approx(theirs.res_bus.vm_pu[1], abs=1e-9)
    assert net.res_shunt.q_mvar[0] == pytest.approx(-6.0 * net.res_bus.vm_pu[1] ** 2, rel=1e-9)
    # without losses in the table: none given is none
    net.shunt_characteristic_table = net.shunt_characteristic_table.drop(columns="p_mw")
    perunit.runpp(net)
    assert net.res_shunt.p_mw[0] == 0.0

    table = bank().shunt_characteristic_table
    for broken, problem in (
        (table.drop(columns="q_mvar"), "without a q_mvar"),
        (table.rename(columns={"q_mvar": "q_mva"}), "without a q_mvar"),
        (table.assign(q_mvar=[-2.0, -4.0, np.nan]), "without a q_mvar"),
        (pd.concat([table, table.tail(1).assign(q_mvar=-2.0)], ignore_index=True), "more than one row"),
        (table.head(2), "no row"),
    ):
        net = bank()
        net["shunt_characteristic_table"] = broken
        for calculate in (perunit.runpp, perunit.rundcpp):
            with pytest.raises(perunit.NetworkError, match=rf"shunt\[0\].*{problem}"):
                calculate(net)
        # a fault does not read it, and neither does a shunt without a table
        net.shunt["step_dependency_table"] = False
        perunit.runpp(net)
        assert net.res_shunt.q_mvar[0] == pytest.approx(-6.0 * net.res_bus.vm_pu[1] ** 2, rel=1e-9)


@pytest.mark.parametrize("column", ["voltage_ratio", "angle_deg"])
@pytest.mark.parametrize("windings", [2, 3])
def test_a_table_of_a_transformer_without_ratio_or_angle_is_refused(column, windings):
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 20.0, 10.0)]
    pp.create_ext_grid(net, b[0])
    if windings == 2:
        pp.create_transformer(net, b[0], b[1], "25 MVA 110/20 kV", tap_pos=1)
        table, vk = "trafo", {"vk_percent": [12.0] * 3, "vkr_percent": [0.4] * 3}
    else:
        pp.create_transformer3w(net, *b, "63/25/38 MVA 110/20/10 kV", tap_pos=1)
        table = "trafo3w"
        vk = {f"{name}_{side}_percent": [value] * 3 for name, value in (("vk", 10.5), ("vkr", 0.3)) for side in ("hv", "mv", "lv")}
    pp.create_load(net, b[1], 5.0, 1.0)
    net["trafo_characteristic_table"] = pd.DataFrame(
        {"id_characteristic": [0, 0, 0], "step": [0, 1, 2], "voltage_ratio": [1.0, 1.05, 1.1], "angle_deg": [0.0, 3.0, 6.0], **vk}
    )
    net[table]["tap_dependency_table"] = True
    net[table]["id_characteristic_table"] = pd.Series([0], dtype="Int64")
    net[table]["tap_changer_type"] = "Tabular"
    perunit.runpp(net)
    net.trafo_characteristic_table = net.trafo_characteristic_table.rename(columns={column: column.upper()})
    for calculate in (perunit.runpp, perunit.rundcpp):
        with pytest.raises(perunit.NetworkError, match=rf"{table}\[0\].*without a voltage_ratio or an angle_deg"):
            calculate(net)
    # a fault does not read it, nor does a transformer without a table
    net[table]["tap_dependency_table"] = False
    perunit.runpp(net)


def test_an_infinite_value_in_a_table_is_not_one_that_is_missing():
    # an empty cell leaves the transformer its own value; infinity is one that cannot be used
    def net_with(vk_percent=16.0, p_mw=0.2):
        net = pp.create_empty_network(sn_mva=1.0)
        a, b = pp.create_bus(net, 20.0), pp.create_bus(net, 0.4)
        pp.create_ext_grid(net, a)
        pp.create_transformer_from_parameters(
            net, a, b, 0.4, 20.0, 0.4, 1.0, 10.0, 0.0, 0.0, tap_side="hv", tap_neutral=0, tap_pos=3, tap_min=-5, tap_max=5,
            tap_step_percent=2.5, tap_step_degree=0.0, tap_changer_type="Tabular", tap_dependency_table=True, id_characteristic_table=0,
        )  # fmt: skip
        pp.create_load(net, b, 0.3, 0.15)
        pp.create_shunt(net, b, q_mvar=0.0, vn_kv=0.4, step=1, step_dependency_table=True, id_characteristic_table=0)
        net["trafo_characteristic_table"] = pd.DataFrame(
            {"id_characteristic": [0], "step": [3], "voltage_ratio": [1.0], "angle_deg": [0.0], "vk_percent": [vk_percent], "vkr_percent": [1.0]}
        )
        net["shunt_characteristic_table"] = pd.DataFrame({"id_characteristic": [0], "step": [1], "q_mvar": [0.0], "p_mw": [p_mw]})
        return net

    voltage = {}
    for vk_percent in (16.0, 10.0, np.nan):
        net = net_with(vk_percent=vk_percent)
        perunit.runpp(net)
        voltage[vk_percent] = net.res_bus.vm_pu[1]
    assert voltage[16.0] < voltage[10.0] - 0.01 and list(voltage.values())[2] == voltage[10.0]
    with pytest.raises(perunit.NetworkError, match=r"trafo\[0\]\.id_characteristic_table .*infinite short-circuit voltage"):
        perunit.runpp(net_with(vk_percent=np.inf))
    with pytest.raises(perunit.NetworkError, match=r"shunt\[0\]\.id_characteristic_table .*infinite p_mw"):
        perunit.runpp(net_with(p_mw=np.inf))


# --- switches and tap positions that mean nothing --------------------------------


def test_the_impedance_of_a_closed_bus_switch_has_to_be_given():
    # pandapower joins the buses or parts them, depending on whether numba is installed
    net = bank()
    c = pp.create_bus(net, 20.0)
    pp.create_switch(net, 1, c, et="b", z_ohm=np.nan)
    for calculate in (perunit.runpp, perunit.rundcpp):
        with pytest.raises(perunit.NetworkError, match=r"switch\[0\]\.z_ohm"):
            calculate(net)
    net = station()
    pp.create_switch(net, 1, 2, et="b", z_ohm=np.nan)
    with pytest.raises(perunit.NetworkError, match=r"switch\[0\]\.z_ohm"):
        perunit.calc_sc(net)
    # one that is open or at a branch has none to give
    net.switch["closed"] = False
    pp.create_switch(net, 1, 0, et="l", z_ohm=np.nan)
    pp.create_switch(net, 1, 0, et="t", z_ohm=np.nan)
    perunit.calc_sc(net)
    perunit.runpp(net)
    assert net.res_bus.vm_pu.notna().all()


@pytest.mark.parametrize("side", ["hv", "lv"])
@pytest.mark.parametrize("kind", ["Ratio", "Symmetrical"])
@pytest.mark.parametrize("windings", [2, 3])
def test_a_tap_position_that_turns_the_winding_round_is_refused(windings, kind, side):
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 20.0, 10.0)]
    pp.create_ext_grid(net, b[0])
    if windings == 2:
        pp.create_transformer(net, b[0], b[1], "25 MVA 110/20 kV")
        table = net.trafo
    else:
        pp.create_transformer3w(net, *b, "63/25/38 MVA 110/20/10 kV")
        table = net.trafo3w
    pp.create_load(net, b[1], 5.0, 1.0)
    table["tap_side"], table["tap_neutral"], table["tap_changer_type"] = side, 0.0, kind
    table["tap_step_percent"], table["tap_step_degree"] = 12.5, 0.0
    for position in (-8.0, -9.0):  # 12.5 where 1.25 was meant
        table["tap_pos"] = position
        for calculate in (perunit.runpp, perunit.rundcpp):
            with pytest.raises(perunit.NetworkError, match="tap_pos moves the winding voltage to zero or below"):
                calculate(net)
    # what turns the angle has no part along the winding, or half of it
    for degrees in (90.0, 60.0):
        table["tap_pos"], table["tap_step_percent"], table["tap_step_degree"] = -2.0, 2.5, degrees
        theirs = copy.deepcopy(net)
        perunit.runpp(net, negative_i0="pandapower")
        pp.runpp(theirs)
        assert net.res_bus.vm_pu.to_numpy() == pytest.approx(theirs.res_bus.vm_pu.to_numpy(), abs=1e-8, nan_ok=True)
        assert net.res_bus.va_degree.to_numpy() == pytest.approx(theirs.res_bus.va_degree.to_numpy(), abs=1e-6, nan_ok=True)


# --- a refusal names what is wrong -------------------------------------------------


def test_the_setpoint_of_a_dc_line_is_named_by_its_column():
    for column in ("vm_from_pu", "vm_to_pu"):
        net = everything()
        net.gen.drop(net.gen.index, inplace=True)
        net.dcline["in_service"] = True
        net.dcline["to_bus"] = 1
        net.dcline[column] = -1.0
        with pytest.raises(perunit.NetworkError, match=rf"^dcline\[0\]\.{column} has to be a positive voltage$"):
            perunit.runpp(net)


@pytest.mark.parametrize("windings", [2, 3])
def test_transformers_whose_phase_shifts_disagree_are_named_in_a_fault_too(windings):
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, vn_kv) for vn_kv in (110.0, 20.0, 20.0, 10.0)]
    pp.create_ext_grid(net, b[0], s_sc_max_mva=2000.0, rx_max=0.1)
    if windings == 2:
        for bus, shift in ((b[1], 330.0), (b[2], 300.0)):
            pp.create_transformer_from_parameters(net, b[0], bus, 25.0, 110.0, 20.0, 0.5, 11.0, 14.0, 0.07, shift_degree=shift)
        pp.create_line_from_parameters(net, b[1], b[2], 5.0, 0.16, 0.12, 270.0, 0.4)
        names = r"trafo\[0\] and trafo\[1\]"
    else:
        for shift in (330.0, 300.0):
            pp.create_transformer3w_from_parameters(
                net, b[0], b[1], b[3], 110.0, 20.0, 10.0, 40.0, 30.0, 15.0, 10.0, 12.0, 11.0, 0.3, 0.32, 0.35, 30.0, 0.1,
                shift_mv_degree=330.0, shift_lv_degree=shift,
            )  # fmt: skip
        names = r"trafo3w\[0\] and trafo3w\[1\]"
    with pytest.raises(perunit.NetworkError, match=rf"^{names}: the phase shifts .* same vector group"):
        perunit.calc_sc(net, fault="2ph")


def test_the_angle_of_a_converter_is_a_number_or_nothing():
    net = everything()
    net.sgen["current_source"] = True
    net.sgen["current_angle_degree"] = np.nan
    perunit.calc_sc(net)
    for fault in ("3ph", "2ph"):
        net.sgen["current_angle_degree"] = np.inf
        with pytest.raises(perunit.NetworkError, match=r"^sgen\[0\]\.current_angle_degree has to be a number"):
            perunit.calc_sc(copy.deepcopy(net), fault=fault)


@pytest.mark.parametrize("column", ["rn_ohm", "xn_ohm"])
def test_an_infinite_impedance_at_a_neutral_is_refused_by_name(column):
    net = station()
    net.trafo["vector_group"], net.trafo["shift_degree"] = "Dyn11", 330.0
    net.trafo[column] = np.inf
    with pytest.raises(perunit.NetworkError, match=rf"^trafo\[0\]\.{column} is infinite: .*vector_group"):
        perunit.calc_sc(net, 1, fault="1ph")


def test_a_network_without_a_frequency_is_refused_as_one():
    net = station()
    del net["f_hz"]
    for options in ({}, {"ip": True}, {"ith": True, "tk_s": 1.0}, {"fault": "1ph", "ip": True}):
        with pytest.raises(perunit.NetworkError, match="the network has no f_hz"):
            perunit.calc_sc(copy.deepcopy(net), **options)
    with pytest.raises(perunit.NetworkError, match="the network has no f_hz"):
        perunit.runpp(net)


def test_angles_that_differ_by_a_full_turn_are_the_same():
    net = bank()
    expected = copy.deepcopy(net)
    perunit.runpp(expected)
    pp.create_ext_grid(net, 0, va_degree=360.0)
    pp.create_ext_grid(net, 0, va_degree=-720.0)
    perunit.runpp(net)
    pd.testing.assert_frame_equal(net.res_bus[["vm_pu", "va_degree"]], expected.res_bus[["vm_pu", "va_degree"]])
    net.ext_grid.loc[2, "va_degree"] = 330.0
    with pytest.raises(perunit.NetworkError, match=r"two voltage angles: ext_grid\[0\] asks for 0 degrees, ext_grid\[2\] for 330"):
        perunit.runpp(net)


def test_a_dc_power_flow_says_that_it_takes_one_reactance_for_both_directions():
    def net_with(ends, xft_pu, xtf_pu):
        net = pp.create_empty_network(sn_mva=100.0)
        b = [pp.create_bus(net, 110.0) for _ in range(2)]
        pp.create_ext_grid(net, b[0])
        pp.create_line_from_parameters(net, *b, 1.0, 0.0, 0.2 * 121.0, 0.0, 1.0)
        pp.create_impedance(net, *(b[k] for k in ends), rft_pu=0.0, xft_pu=xft_pu, sn_mva=100.0, rtf_pu=0.0, xtf_pu=xtf_pu)
        pp.create_load(net, b[1], 1.0)
        return net

    with pytest.warns(UserWarning, match=r"impedance\[0\]: xft_pu and xtf_pu differ.* xft_pu for both"):
        perunit.rundcpp(net := net_with((0, 1), 0.1, 0.3))
    assert net.res_impedance.p_from_mw[0] == pytest.approx(2 / 3)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        perunit.runpp(net)  # reads both
        perunit.rundcpp(net_with((0, 1), 0.1, 0.1))
        net.impedance["in_service"] = False
        perunit.rundcpp(net)


@pytest.mark.parametrize("degrees", [30.0, -4.0])
def test_an_impedance_that_turns_the_phases_has_one_reactance_in_a_dc_power_flow(degrees):
    """Behind an angle the 0.01 + 0.1j of a transformer are two unlike pairs of numbers in ``net.impedance``. Beside a line of
    0.2 the angle drives a current around the loop, which pandapower leaves out."""
    net = pp.create_empty_network(sn_mva=100.0)
    b = [pp.create_bus(net, 110.0) for _ in range(2)]
    pp.create_ext_grid(net, b[0])
    pp.create_line_from_parameters(net, *b, 1.0, 0.0, 0.2 * 121.0, 0.0, 1.0)
    turned = [complex(0.01, 0.1) * np.exp(1j * np.radians(angle)) for angle in (-degrees, degrees)]
    assert abs(turned[0].imag - turned[1].imag) > 1e-3
    pp.create_impedance(
        net, *b, rft_pu=turned[0].real, xft_pu=turned[0].imag, rtf_pu=turned[1].real, xtf_pu=turned[1].imag, sn_mva=100.0,
        gf_pu=(1 / complex(0.01, 0.1) - 1 / turned[0]).real, bf_pu=(1 / complex(0.01, 0.1) - 1 / turned[0]).imag,
        gt_pu=(1 / complex(0.01, 0.1) - 1 / turned[1]).real, bt_pu=(1 / complex(0.01, 0.1) - 1 / turned[1]).imag,
    )  # fmt: skip
    pp.create_load(net, b[1], 1.0)
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        perunit.rundcpp(net)
    assert not any("xft_pu and xtf_pu differ" in str(warning.message) for warning in seen)
    # d is the angle from one bus to the other: d / 0.2 + (d - angle) / 0.1 = 0.01
    angle = np.radians(degrees)
    d = (0.01 + angle / 0.1) / (1 / 0.2 + 1 / 0.1)
    assert net.res_impedance.p_from_mw[0] == pytest.approx((d - angle) / 0.1 * 100.0, rel=1e-9)
    assert net.res_line.p_from_mw[0] == pytest.approx(d / 0.2 * 100.0, rel=1e-9)
