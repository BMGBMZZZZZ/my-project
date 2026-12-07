"""What is planned and not delivered refuses to run, by name."""

from __future__ import annotations

import pytest

from perunit_study import interfaces


@pytest.mark.parametrize("name", sorted(interfaces.PLANNED))
def test_every_planned_entry_refuses(name):
    with pytest.raises(interfaces.NotInThisStage, match=name):
        getattr(interfaces, name)()


def test_the_list_is_the_one_agreed_for_this_stage():
    assert set(interfaces.PLANNED) == {
        "oltc", "capacitor_switching", "converter_reactive_modes", "short_circuit_scan", "motor_start",
        "minimum_mode_cover", "dual_index", "sensitivity_rerun", "droop_power_flow", "voltage_stability_margin",
        "sequence_networks", "asymmetric_short_circuit", "converter_current_source", "time_series",
    }
