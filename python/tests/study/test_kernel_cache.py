"""The network ``Kernel.realise`` returns is the one of the model and the scenario it was asked for.

A kernel keeps the networks it has built and rewrites their tables. Here
every answer is held against that of a kernel that builds each network anew.
The builder is a small one written for these tests, so they need no checkout:
an external grid, a line, a load, a motor, a converter, a capacitor, a
transformer with a load behind it.
"""

from __future__ import annotations

import copy
import pickle
import re

import numpy as np
import pandapower as pp
import pandas as pd
import pytest

import perunit
from perunit_study.kernel import Kernel, ResultTable, value

BUILDER = '''
import pandapower as pp

def build_network(model, scenario):
    net = pp.create_empty_network(f_hz=50.0, sn_mva=10.0)
    grid, plant = pp.create_bus(net, 35.0), pp.create_bus(net, 35.0)
    def of(table, asset):
        return scenario.get(table, {}).get(asset, {})
    source, load = of("sources", "PV"), model["loads"][0]
    where = {
        "GRID": ("ext_grid", pp.create_ext_grid(net, grid, in_service=scenario["switches"].get("PCC", False))),
        "LINE": ("line", pp.create_line_from_parameters(net, grid, plant, model["km"], r_ohm_per_km=0.3, x_ohm_per_km=0.35, c_nf_per_km=10.0, max_i_ka=0.4)),
        "LOAD": ("load", pp.create_load(net, plant, of("loads", "LOAD").get("p_mw", load["p_mw"]), of("loads", "LOAD").get("q_mvar", load["q_mvar"]), in_service=of("loads", "LOAD")["in_service"])),
        "MOTOR": ("motor", pp.create_motor(net, plant, 2.0, 0.85, efficiency_percent=95.0, loading_percent=of("motors", "MOTOR").get("loading_percent", 100.0), in_service=of("motors", "MOTOR")["in_service"])),
        "PV": ("sgen", pp.create_sgen(net, plant, source.get("p_mw", 0.0), source.get("q_mvar", 0.0), sn_mva=5.0, in_service=source["mode"] != "off")),
        "CAP": ("shunt", pp.create_shunt(net, plant, q_mvar=-3.0, in_service=scenario["capacitors"]["CAP"])),
    }
    low = pp.create_bus(net, 10.0)
    where["TR"] = ("trafo", pp.create_transformer_from_parameters(net, plant, low, 5.0, 35.0, 10.5, 0.5, 7.5, 0.0, 0.0))
    pp.create_load(net, low, 2.0, 1.0)
    switches = {"S": pp.create_switch(net, plant, where["LINE"][1], et="l", closed=scenario["switches"]["S"])}
    net["tr4_metadata"] = {"equipment_indices": where, "switch_indices": switches, "ac_bus_indices": {"PLANT": plant}}
    return net
'''


def model(km: float) -> dict:
    return {
        "km": km,
        "external_grids": [{"id": "GRID", "switch_id": "PCC"}],
        "switches": [{"id": "S", "default_closed": True}],
        "generators": [],
        "converters": [{"id": "PV", "sc_reference": {"current_multiple_pu": 1.2}}],
        "loads": [{"id": "LOAD", "p_mw": 8.0, "q_mvar": 4.0}],
        "motors": [{"id": "MOTOR", "efficiency_percent": 95.0, "cos_phi": 0.85}],
        "capacitors": [{"id": "CAP"}],
    }


def scenario() -> dict:
    return {
        "switches": {"PCC": True, "S": True},
        "sources": {"PV": {"mode": "pq", "p_mw": 1.0, "q_mvar": 0.0}},
        "loads": {"LOAD": {"in_service": True, "p_mw": 8.0, "q_mvar": 4.0}},
        "motors": {"MOTOR": {"in_service": True, "loading_percent": 100.0}},
        "capacitors": {"CAP": False},
    }


@pytest.fixture()
def kernels(tmp_path):
    """One that keeps its networks, and one that builds every network anew."""
    path = tmp_path / "builder.py"
    path.write_text(BUILDER, encoding="utf-8")
    return Kernel(path), Kernel(path, cache=False)


def voltage(kernel: Kernel, of: dict, at: dict, out=()) -> float:
    net = kernel.realise(of, at, out)
    assert kernel.run_power_flow(net)
    return value(net, "res_bus", 1, "vm_pu")


def test_models_that_come_and_go(kernels):
    kept, anew = kernels
    lengths = [1.0 + 2.0 * k for k in range(12)]
    expected = [voltage(anew, model(km), scenario()) for km in lengths]
    # none of them outlives its turn, so that its address is used again
    assert [voltage(kept, model(km), scenario()) for km in lengths] == pytest.approx(expected, abs=1e-10)

    base = model(1.0)

    def variant(km):
        return voltage(kept, {**base, "km": km}, scenario())

    assert [variant(km) for km in lengths] == pytest.approx(expected, abs=1e-10)


def test_a_model_changed_in_place(kernels):
    kept, anew = kernels
    ours = model(1.0)
    first = voltage(kept, ours, scenario())
    ours["km"] = 20.0
    assert voltage(kept, ours, scenario()) == pytest.approx(voltage(anew, model(20.0), scenario()), abs=1e-10)
    ours["km"] = 1.0
    assert voltage(kept, ours, scenario()) == pytest.approx(first, abs=1e-10)
    # further inside
    ours["loads"][0]["p_mw"] = 2.0
    bare = {**scenario(), "loads": {"LOAD": {"in_service": True}}}
    assert voltage(kept, ours, bare) == pytest.approx(voltage(anew, ours, bare), abs=1e-10)


CHANGES = {
    "loads": lambda s: s["loads"]["LOAD"].update(p_mw=2.0),
    "motors": lambda s: s["motors"]["MOTOR"].update(loading_percent=30.0),
    "sources": lambda s: s["sources"]["PV"].update(p_mw=4.0),
    "capacitors": lambda s: s["capacitors"].update(CAP=True),
    "switches": lambda s: s["switches"].update(S=False),
}


@pytest.mark.parametrize("part", CHANGES)
def test_a_scenario_changed_in_place(kernels, part):
    kept, anew = kernels
    ours, at = model(5.0), scenario()
    before = voltage(kept, ours, at)
    CHANGES[part](at)
    after = voltage(kept, ours, at)
    assert after == pytest.approx(voltage(anew, ours, copy.deepcopy(at)), abs=1e-10, nan_ok=True)
    assert not after == pytest.approx(before, abs=1e-6)


def test_what_is_out_of_service_may_be_given_by_anything_that_can_be_gone_through_once(kernels):
    kept, anew = kernels
    assert voltage(anew, model(5.0), scenario(), ["LINE"]) != voltage(anew, model(5.0), scenario()), "the line matters"
    out = voltage(kept, model(5.0), scenario(), (asset for asset in ["LINE"]))
    assert out != out, "the bus behind the line has no voltage"


def test_a_scenario_that_failed_half_way_is_not_taken_for_written(kernels):
    kept, anew = kernels
    ours, at = model(5.0), scenario()
    expected = voltage(kept, ours, at)
    broken = copy.deepcopy(at)
    broken["loads"]["LOAD"]["p_mw"] = 1.0
    broken["motors"]["MOTOR"]["loading_percent"] = "much"
    with pytest.raises(ValueError):
        kept.realise(ours, broken)
    assert voltage(kept, ours, at) == pytest.approx(expected, abs=1e-10)


def test_networks_are_built_once_and_not_kept_for_ever(kernels):
    kept, _ = kernels
    ours, at = model(5.0), scenario()
    net = kept.realise(ours, at)
    # equal contents are the same model, whichever object holds them
    assert kept.realise(copy.deepcopy(ours), {**at, "capacitors": {"CAP": True}}) is net
    built = []
    build = kept._builder.build_network
    kept._builder.build_network = lambda *args: built.append(1) or build(*args)
    for km in range(1, 41):
        kept.realise(model(float(km)), at)
    kept.realise(model(40.0), at)
    assert len(built) == 39, "one for every length that was not there"
    import gc
    import weakref

    gone = weakref.ref(net.bus)
    del net
    gc.collect()
    assert gone() is None, "the network of a model of long ago is let go"


CHANGER = {"transformers": ["TR"], "side": "hv", "steps_each_side": 8, "step_percent": 1.25}


def behind_the_transformer(kernel: Kernel, at: dict) -> float:
    net = kernel.realise(model(5.0), at)
    assert kernel.run_power_flow(net)
    return value(net, "res_bus", 2, "vm_pu")


def test_a_tap_position_is_not_that_of_the_scenario_before(kernels):
    kept, anew = kernels
    tapped = scenario() | {"tap_changer": CHANGER, "taps": {"TR": -4}}
    raised, as_built = behind_the_transformer(anew, tapped), behind_the_transformer(anew, scenario())
    assert raised > as_built + 0.04
    for other in (
        scenario(),
        scenario() | {"tap_changer": CHANGER},
        scenario() | {"tap_changer": CHANGER, "taps": {}},
        scenario() | {"taps": {"TR": -4}},
        scenario() | {"tap_changer": CHANGER | {"transformers": []}, "taps": {"TR": 0}},
    ):
        assert behind_the_transformer(kept, tapped) == raised
        assert behind_the_transformer(kept, other) == as_built == behind_the_transformer(anew, other)


@pytest.mark.parametrize("fast", [True, False])
def test_what_a_power_flow_warns_of_is_passed_on(kernels, fast):
    kernel, _ = kernels
    kernel.fast = fast
    net = kernel.realise(model(5.0), scenario() | {"tap_changer": CHANGER, "taps": {"TR": 12}})
    with pytest.warns(UserWarning, match=r"trafo\[0\]: tap_pos is outside of the range from tap_min to tap_max"):
        assert kernel.run_power_flow(net)


@pytest.mark.parametrize(
    "options",
    [
        {"enforce_q_lims": True, "algorithm": "nr_damped"}, {"enforce_q_lims": True, "algorithm": "fdxb"},
        {"enforce_q_lims": True, "init": "continuation"}, {"enforce_q_lims": 1}, {"tolerance_mva": 0.0},
        {"tolerance_mva": float("inf")}, {"tolerance_mva": True}, {"max_iteration": 2.7}, {"max_iteration": "10"},
        {"max_iteration": 0}, {"init": "results"}, {"algorithm": "gs"},
    ],
    ids=str,
)  # fmt: skip
def test_what_runpp_refuses_is_refused(kernels, options):
    kernel, _ = kernels
    net = kernel.realise(model(5.0), scenario())
    assert kernel.run_power_flow(net, init="auto")
    with pytest.raises((TypeError, ValueError)) as theirs:
        perunit.runpp(kernel.realise(model(5.0), scenario()), **options)
    with pytest.raises(type(theirs.value), match=re.escape(str(theirs.value))):
        kernel.run_power_flow(net, **options)


def test_a_result_table_is_read_copied_and_saved_like_a_dataframe(kernels):
    kernel, _ = kernels
    net = kernel.realise(model(5.0), scenario())
    assert kernel.run_power_flow(net)
    table = net.res_bus
    assert isinstance(table, ResultTable) and len(table) == len(net.bus) == 3
    assert "vm_pu" in table and "vm" not in table and list(table) == list(table.frame.columns)
    assert np.array_equal(np.asarray(table), table.frame.to_numpy()) and pd.DataFrame(table).shape == table.frame.shape
    for of_it in (pp.from_json_string(pp.to_json(net)), copy.deepcopy(net), pickle.loads(pickle.dumps(net))):
        for name in ("res_bus", "res_line", "res_trafo", "res_load"):
            again, column = of_it[name], next(iter(net[name]))
            assert list(again) == list(net[name])
            assert value(of_it, name, 0, column) == pytest.approx(value(net, name, 0, column), rel=1e-13)
