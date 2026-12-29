"""perunit's functions in the places of pandapower's: its options, its loops over controllers and time steps, its exceptions."""

from __future__ import annotations

import pickle
import sys

import numpy as np
import pandapower as pp
import pandas as pd
import pytest
from pandapower.auxiliary import LoadflowNotConverged
from pandapower.control import ConstControl, DiscreteTapControl, run_control
from pandapower.shortcircuit import calc_sc
from pandapower.timeseries import DFData, OutputWriter, run_timeseries

import perunit


def network() -> pp.pandapowerNet:
    """A transformer with a tap changer, a line, a load."""
    net = pp.create_empty_network(sn_mva=10.0)
    hv, mv, end = pp.create_bus(net, 110.0), pp.create_bus(net, 20.0), pp.create_bus(net, 20.0)
    pp.create_ext_grid(net, hv, vm_pu=1.02, s_sc_max_mva=3000.0, rx_max=0.1, s_sc_min_mva=2000.0, rx_min=0.1)
    pp.create_transformer(net, hv, mv, "25 MVA 110/20 kV")
    pp.create_line_from_parameters(net, mv, end, 8.0, r_ohm_per_km=0.16, x_ohm_per_km=0.12, c_nf_per_km=200.0, max_i_ka=0.4)
    pp.create_load(net, end, 12.0, 4.0)
    return net


# --- the loop over controllers


def regulated(run, **options) -> pp.pandapowerNet:
    net = network()
    DiscreteTapControl(net, 0, 1.03, 1.05, tol=1e-6)
    run_control(net, run=run, **options)
    return net


@pytest.mark.parametrize("options", [{}, {"continue_on_divergence": True}, {"check_each_level": False}, {"tolerance_mva": 1e-9, "max_iteration": 20}])
def test_a_tap_changer_regulated_by_pandapowers_loop(options):
    ours, theirs = regulated(perunit.runpp, **options), regulated(pp.runpp, **options)
    assert ours.trafo.tap_pos.tolist() == theirs.trafo.tap_pos.tolist() != network().trafo.tap_pos.tolist()
    assert ours.res_bus.vm_pu.to_numpy() == pytest.approx(theirs.res_bus.vm_pu.to_numpy(), abs=1e-9)


def test_pandapowers_own_power_flow_with_controllers_that_runs_perunit():
    """It hands every one of its options on to the function named by ``run``."""
    ours, theirs = network(), network()
    for net, options in ((ours, {"run": perunit.runpp}), (theirs, {})):
        DiscreteTapControl(net, 0, 1.03, 1.05, tol=1e-6)
        pp.runpp(net, run_control=True, **options)
    assert ours.trafo.tap_pos.tolist() == theirs.trafo.tap_pos.tolist()
    assert ours.res_bus.vm_pu.to_numpy() == pytest.approx(theirs.res_bus.vm_pu.to_numpy(), abs=1e-9)


# --- the loop over time steps


def series(run, shares, *, regulate: bool = False, **options) -> dict[str, np.ndarray]:
    net = network()
    source = DFData(pd.DataFrame({"p": 12.0 * np.asarray(shares)}))
    ConstControl(net, "load", "p_mw", element_index=0, profile_name="p", data_source=source)
    if regulate:
        DiscreteTapControl(net, 0, 1.03, 1.05, tol=1e-6, level=1)
    writer = OutputWriter(net, time_steps=range(len(shares)), output_path=None, log_variables=[("res_bus", "vm_pu"), ("res_line", "loading_percent"), ("res_ext_grid", "p_mw")])
    run_timeseries(net, time_steps=range(len(shares)), run=run, verbose=False, **options)
    out = {name: np.array(table, dtype=float) for name, table in writer.output.items() if name.startswith("res_")}
    return {**out, "failed": np.array(writer.output["Parameters"]["powerflow_failed"], dtype=float)}


def assert_same_series(ours, theirs, abs):
    assert ours.keys() == theirs.keys() and len(ours) == 4
    for name, values in theirs.items():
        assert ours[name] == pytest.approx(values, abs=abs, nan_ok=True), name


@pytest.mark.parametrize("regulate", [False, True])
def test_a_time_series_of_pandapower_with_perunits_power_flow(regulate):
    shares = np.linspace(0.4, 1.3, 9)
    ours = series(perunit.runpp, shares, regulate=regulate, recycle=False)
    assert_same_series(ours, series(pp.runpp, shares, regulate=regulate, recycle=False), 1e-6)
    assert np.isfinite(ours["res_bus.vm_pu"]).all() and np.ptp(ours["res_ext_grid.p_mw"]) > 5.0


def test_a_time_series_that_would_read_pandapowers_own_arrays_is_refused():
    """It asks for voltages only and calculates the rest from ``net._ppc``, which is not perunit's, or that of an earlier run."""
    net = network()
    ConstControl(net, "load", "p_mw", element_index=0, profile_name="p", data_source=DFData(pd.DataFrame({"p": [1.0, 2.0]})))
    OutputWriter(net, time_steps=range(2), output_path=None, log_variables=[("res_bus", "vm_pu")])
    pp.runpp(net)
    with pytest.raises(ValueError, match="only_v_results=True.*recycle=False"):
        run_timeseries(net, time_steps=range(2), run=perunit.runpp, verbose=False)


def test_a_dc_time_series():
    shares = np.linspace(0.4, 1.3, 5)
    assert_same_series(series(perunit.rundcpp, shares), series(pp.rundcpp, shares), 1e-6)


def test_a_step_without_a_solution_does_not_end_the_series_if_it_is_not_to():
    shares = [0.5, 60.0, 0.6]
    ours = series(perunit.runpp, shares, recycle=False, continue_on_divergence=True)
    assert_same_series(ours, series(pp.runpp, shares, recycle=False, continue_on_divergence=True), 1e-6)
    assert ours["failed"].tolist() == [0.0, 1.0, 0.0]
    with pytest.raises(LoadflowNotConverged):
        series(perunit.runpp, shares, recycle=False)


# --- exceptions


def unsolvable() -> pp.pandapowerNet:
    net = network()
    net.load["p_mw"] = 1e4
    return net


def test_a_failure_is_of_both_kinds():
    with pytest.raises(LoadflowNotConverged, match="did not converge within 10 Newton steps") as failure:
        perunit.runpp(unsolvable())
    error = failure.value
    assert isinstance(error, perunit.PowerFlowNotConverged) and isinstance(error, perunit.SolverError)
    assert type(error).__name__ == "PowerFlowNotConverged"
    # from a worker process to the one that waits for it
    again = pickle.loads(pickle.dumps(error))
    assert type(again) is type(error) and again.args == error.args


def test_a_failure_of_the_solver_itself_too():
    net = network()
    end = pp.create_bus(net, 20.0)
    for x in (0.1, -0.1):  # which cancel: nothing holds the bus
        pp.create_impedance(net, 2, end, rft_pu=0.0, xft_pu=x, sn_mva=10.0)
    for function in (perunit.runpp, perunit.rundcpp):
        with pytest.raises(LoadflowNotConverged, match="leave the angle at bus 3 undetermined") as failure:
            function(net)
        assert isinstance(failure.value, perunit.SolverError)
        assert not isinstance(failure.value, perunit.PowerFlowNotConverged)


def test_without_pandapower_a_failure_is_perunits_own(monkeypatch):
    monkeypatch.delitem(sys.modules, "pandapower.auxiliary")
    with pytest.raises(perunit.PowerFlowNotConverged) as failure:
        perunit.runpp(unsolvable())
    assert type(failure.value) is perunit.PowerFlowNotConverged


# --- pandapower's options


def defaults(function) -> dict:
    import inspect

    return {
        name: parameter.default
        for name, parameter in inspect.signature(function).parameters.items()
        if parameter.default is not inspect.Parameter.empty
    }


@pytest.mark.parametrize("ours, theirs", [(perunit.runpp, pp.runpp), (perunit.rundcpp, pp.rundcpp), (perunit.calc_sc, calc_sc)])
def test_every_option_of_pandapowers_with_its_default(ours, theirs):
    net, plain = network(), network()
    ours(net, **defaults(theirs))
    ours(plain)
    for name in ("res_bus", "res_line", "res_bus_sc"):
        if len(plain.get(name, ())):
            pd.testing.assert_frame_equal(net[name], plain[name])


@pytest.mark.parametrize("option", [
    {"numba": False}, {"lightsim2grid": "auto"}, {"check_connectivity": False}, {"recycle": None}, {"recycle": False},
    {"recycle": {"bus_pq": True, "gen": False, "trafo": False, "only_v_results": False, "batch_read": False}},
    {"switch_rx_ratio": 2.0}, {"trafo3w_losses": "hv"}, {"calculate_voltage_angles": np.True_},
], ids=str)
def test_options_that_change_nothing(option):
    for function in (perunit.runpp, perunit.rundcpp):
        net = network()
        function(net, **option)
        assert net.converged


REFUSED = [
    ({"calculate_voltage_angles": False}, "always calculated"),
    # above 70 kV pandapower takes it as True, elsewhere as False
    ({"calculate_voltage_angles": "auto"}, "always calculated"),
    ({"trafo_model": "pi"}, "T equivalent"),
    ({"trafo_loading": "power"}, "current"),
    ({"enforce_p_lims": True}, "active power"),
    ({"voltage_depend_loads": False}, "const_z_p_percent"),
    ({"consider_line_temperature": True}, "temperature"),
    ({"run_control": True}, "pandapower.control.run_control"),
    ({"distributed_slack": True}, "slack"),
    ({"tdpf": True}, "temperature"),
    ({"init_vm_pu": 1.0}, "init"),
    ({"init_va_degree": np.zeros(3)}, "init"),
    ({"switch_rx_ratio": 10}, "2"),
    ({"trafo3w_losses": "star"}, "loss_side"),
    ({"delta_q": 1e-3}, "tolerance"),
    ({"neglect_open_switch_branches": True}, "energised"),
    ({"only_v_results": True}, "recycle=False"),
]


@pytest.mark.parametrize("option, reason", REFUSED, ids=[next(iter(option)) for option, _ in REFUSED])
def test_options_that_would_change_the_result_are_refused_by_name(option, reason):
    name = next(iter(option))
    for function in (perunit.runpp, perunit.rundcpp):
        net = network()
        function(net)
        before = net.res_bus.copy()
        with pytest.raises(ValueError, match=rf"{name}=.*{reason}"):
            function(net, **option)
        pd.testing.assert_frame_equal(net.res_bus, before)  # left as it was


@pytest.mark.parametrize("option, reason", [
    ({"use_pre_fault_voltage": True}, "voltage factor"),
    ({"return_all_currents": True}, "run it per fault"),
])
def test_options_of_the_short_circuit_that_are_not_offered(option, reason):
    with pytest.raises(ValueError, match=rf"{next(iter(option))}=.*{reason}"):
        perunit.calc_sc(network(), **option)


def test_a_misspelt_option_is_one_nobody_has():
    for function in (perunit.runpp, perunit.rundcpp, perunit.calc_sc):
        with pytest.raises(TypeError, match=rf"{function.__name__}\(\) got an unexpected keyword argument 'tolerence_mva'"):
            function(network(), tolerence_mva=1e-3)
