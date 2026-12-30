"""What all tests share: empty networks of pandapower in a tenth of the time.

The tests make networks by the thousand, and pandapower takes 0.1 s for an empty one. ``pandapower.create_empty_network``
hands out copies here; ``test_empty_network.py`` checks that a copy is what pandapower makes."""

import copy

try:
    import pandapower
except ImportError:
    pandapower = None

if pandapower is not None:
    made_by_pandapower = pandapower.create_empty_network
    _empty = made_by_pandapower()

    def create_empty_network(name="", f_hz=50.0, sn_mva=1, add_stdtypes=True):
        if not add_stdtypes:
            return made_by_pandapower(name, f_hz, sn_mva, add_stdtypes)
        net = copy.deepcopy(_empty)
        net["name"], net["f_hz"], net["sn_mva"] = name, f_hz, sn_mva
        return net

    create_empty_network.made_by_pandapower = made_by_pandapower
    pandapower.create_empty_network = create_empty_network
