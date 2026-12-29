"""What is planned and not delivered refuses to run, by name."""

from __future__ import annotations

import pytest

from perunit_study import interfaces
from perunit_study.kernel import Kernel


@pytest.mark.parametrize("name", sorted(interfaces.PLANNED))
def test_every_planned_entry_refuses(name):
    with pytest.raises(interfaces.NotInThisStage, match=name):
        getattr(interfaces, name)()


def test_the_list_is_the_one_agreed_for_this_stage():
    assert set(interfaces.PLANNED) == {"converter_current_source", "time_series"}


def test_the_kernel_calculates_unbalanced_faults():
    """Stages K1 and K2, which used to be on that list."""
    pp = pytest.importorskip("pandapower")
    net = pp.create_empty_network(sn_mva=1.0)
    bus = pp.create_bus(net, 10.5)
    pp.create_ext_grid(net, bus, s_sc_max_mva=300.0, rx_max=0.1)
    kernel = object.__new__(Kernel)
    kernel.backend = "perunit"
    found = {}
    for fault in ("3ph", "2ph"):
        kernel.short_circuit(net, fault=fault, case="max")
        found[fault] = float(net.res_bus_sc.ikss_ka[bus])
    assert found["3ph"] == pytest.approx(300.0 / (3**0.5 * 10.5))
    assert found["2ph"] == pytest.approx(3**0.5 / 2 * found["3ph"])
