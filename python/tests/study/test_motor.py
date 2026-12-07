"""Static motor starting (framework 6.5), with a case worked by hand."""

from __future__ import annotations

import math

import pytest

import mini
from perunit_study import motor
from perunit_study.inputs import Mode, Scenario, Section
from perunit_study.model import NetworkModel
from perunit_study.topology import NO_EVENT

ONE_SIDE = {"SW_TIE_NEW_35": True, "SW_TIE_LOAD_35": False, "SW_TIE_LOAD_10": False}
GRID = Mode("G", "MINE", {**ONE_SIDE, **mini.MINE})
ISLAND = Mode("I", "ISLAND", {**ONE_SIDE, **mini.ISLAND})


@pytest.fixture()
def network(cfg_controls):
    return NetworkModel(mini.mini_model(), cfg_controls)


def start(network, cfg, kernel, mode, dispatch, state="G"):
    judge = motor.make_judge(network, kernel, cfg, {"X": "MOTOR_I"})
    availability = "NONE" if mode.pcc == "ISLAND" else "BOTH"
    cell = judge(Scenario(Section("X", state, "test", {"MOTOR_I": 0.0, **dispatch}), availability, NO_EVENT), mode)
    return cell, {v.criterion: v for v in cell.verdicts}


def test_voltage_dip_by_hand(network, cfg_controls, kernel):
    """A slack at 1.0 p.u., one transformer, nothing running, the motor starts.

    Locked rotor: 6 x 2.5 / (0.91 x 0.82) = 20.10 MVA at power factor 0.2,
    as an impedance: y = (0.04020 - j0.19697) p.u. on 100 MVA. Behind the
    transformer z = 0.02 + j0.29933 p.u. the voltage is |1 / (1 + z y)| =
    0.94358 p.u.: 5.6 % down, against 15 % allowed.
    """
    cell, verdicts = start(network, cfg_controls, kernel, GRID, {})
    s = 6 * 2.5 / (0.91 * 0.82) / 100
    y = complex(0.2 * s, -s * math.sqrt(1 - 0.2**2))
    z = complex(0.5 / 100 * 4, math.sqrt(7.5**2 - 0.5**2) / 100 * 4)
    v = abs(1 / (1 + z * y))
    assert v == pytest.approx(0.94358, abs=1e-5)  # the number worked out on paper
    assert cell.record["vm_before_pu"] == pytest.approx(1.0, abs=1e-12) and cell.record["vm_during_pu"] == pytest.approx(v, abs=1e-9)
    assert cell.passed and verdicts["motor_start_voltage"].margin == pytest.approx(v - 0.85, abs=1e-9)
    assert not verdicts["converter_current"].evaluated  # grid connected: no converter limit to hold


def test_taps_and_capacitors_stay_where_they_were_before_the_start(network, cfg_controls, kernel):
    # 10 + j4 MVA running: the changer has gone one step down before the start (the case of the control tests)
    cell, _ = start(network, cfg_controls, kernel, GRID, {"LOAD_I_IMPORTANT": -10.0})
    assert cell.record["taps"] == "TR_MAIN_I=-1" and cell.record["vm_before_pu"] == pytest.approx(1.011421, abs=1e-6)
    assert cell.record["vm_during_pu"] < 0.9875  # far outside the dead band, and no further step was taken
    assert cell.passed


def test_the_limit_is_the_configured_one(network, cfg_controls, kernel):
    cfg_controls["voltage"]["motor_start"]["10"]["lower"] = -0.05
    cell, verdicts = start(network, cfg_controls, kernel, GRID, {})
    assert not cell.passed and cell.binding == "motor_start_voltage" and verdicts["motor_start_voltage"].margin < 0


def test_off_grid_the_converter_current_is_held_against_its_limit(network, cfg_controls, kernel):
    cell, verdicts = start(network, cfg_controls, kernel, ISLAND, {"LOAD_I_IMPORTANT": -5.0}, state="I")
    current = verdicts["converter_current"]
    assert current.evaluated and current.passed and cell.passed
    # the current of the balancing converter in p.u. of its rating, from its power and terminal voltage
    assert "BESS_A" in current.detail and 0 < 1.5 * (1 - current.margin) < 1.5
    for item in network.data["converters"]:
        item["sc_reference"]["current_multiple_pu"] = 0.5
    cell, verdicts = start(network, cfg_controls, kernel, ISLAND, {"LOAD_I_IMPORTANT": -5.0}, state="I")
    assert not cell.passed and motor.REVIEW in verdicts["converter_current"].detail  # marked for a transient study, not a pass


def test_a_mode_that_is_not_allowed_or_leaves_the_motor_bus_dead_fails(network, cfg_controls, kernel):
    cell, _ = start(network, cfg_controls, kernel, Mode("S", "MINE", {**mini.SPLIT, **mini.MINE}), {})
    assert not cell.passed and cell.binding == "interlock"
