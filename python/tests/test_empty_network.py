"""The empty networks ``conftest.py`` hands out are those pandapower makes."""

import pandapower as pp
import pandas as pd
import pytest


@pytest.mark.parametrize("options", [{}, {"name": "x", "f_hz": 60.0, "sn_mva": 100.0}, {"add_stdtypes": False}])
def test_a_copy_is_what_pandapower_makes(options):
    copied, made = pp.create_empty_network(**options), pp.create_empty_network.made_by_pandapower(**options)
    assert type(copied) is type(made)
    assert list(copied) == list(made)
    for name, value in made.items():
        if isinstance(value, pd.DataFrame):
            pd.testing.assert_frame_equal(copied[name], value)
        else:
            assert copied[name] == value, name


def test_no_copy_knows_of_another():
    first, second = pp.create_empty_network(), pp.create_empty_network()
    pp.create_bus(first, 10.0)
    first.std_types["line"].clear()
    assert second.bus.empty and pp.create_empty_network().bus.empty
    assert second.std_types["line"] and pp.create_empty_network().std_types["line"]
