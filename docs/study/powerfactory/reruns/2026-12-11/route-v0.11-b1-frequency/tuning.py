"""Override only the B1 active-power droop in the archived RMS runners."""

import math


def apply_b1_droop(support, mp):
    if not 0 < mp <= 0.04:
        raise ValueError("Expected a B1 droop coefficient in (0, 0.04].")
    original = support.parameter_set
    index = support.PARAMS.split(",").index("mp")

    def parameters(device, mode, *args, **kwargs):
        values = original(device, mode, *args, **kwargs)
        if mode == "B1":
            assert math.isclose(values[index], 0.04, abs_tol=1e-12), values[index]
            values[index] = mp
        return values

    support.parameter_set = parameters
