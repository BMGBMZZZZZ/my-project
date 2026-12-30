"""A transformer written as an impedance element."""

import copy

import numpy as np
import pandapower as pp


def pi_section(net, a, b, r, x, charging, ratio, shift_degree, sn_mva):
    """A branch of a MATPOWER case, as its reader writes it into an impedance element: a transformer of the ratio
    and the angle at bus a, and behind it an impedance with half of the charging at either end."""
    y, turn = 1.0 / complex(r, x), np.exp(1j * np.deg2rad(shift_degree))
    y_ab, y_ba = -y * turn / ratio, -y / turn / ratio
    y_aa, y_bb = (y + 0.5j * charging) / ratio**2, y + 0.5j * charging
    z_ab, z_ba, leg_a, leg_b = -1.0 / y_ab, -1.0 / y_ba, y_aa + y_ab, y_bb + y_ba
    return pp.create_impedance(
        net, a, b, z_ab.real, z_ab.imag, sn_mva, z_ba.real, z_ba.imag, gf_pu=leg_a.real, bf_pu=leg_a.imag, gt_pu=leg_b.real, bt_pu=leg_b.imag
    )


def rounded(net, how):
    """The same network with as few digits in ``net.impedance`` as tables have: "6 digits", "5 decimals", "float32"."""
    net = copy.deepcopy(net)
    for column in net.impedance:
        if column.endswith("_pu"):
            values = net.impedance[column].to_numpy(dtype=float)
            if how == "float32":
                values = values.astype(np.float32).astype(float)
            elif how.endswith(" decimals"):
                values = np.round(values, int(how.split()[0]))
            else:
                values = np.array([float(f"{value:.{int(how.split()[0]) - 1}e}") for value in values])
            net.impedance[column] = values
    return net
