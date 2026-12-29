"""A transformer written as an impedance element."""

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
