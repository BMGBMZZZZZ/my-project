"""Apply a per-phase limit at the final positive/negative-sequence source port."""
from math import isfinite


def configure(block, guard=0.002, knee=0.0):
    if not 0.0 <= guard < .02 or not 0.0 <= knee <= .20 or not isfinite(guard+knee):
        raise ValueError("Invalid current projection guard or knee.")
    equations=list(block.sAddEquat)
    old=("u1r_in", "u1i_in", "u2r_in", "u2i_in")
    assert {eq.split(" = ")[0] for eq in equations[-4:]}==set(old)
    # Form the current implied by the voltage emitted by the dynamic states.
    equations[-4:]=[f"port_{eq}" for eq in equations[-4:]]
    equations += [
        "port_j1r = (port_u1i_in-ui)/xl",
        "port_j1i = (ur-port_u1r_in)/xl",
        "port_j2r = (port_u2i_in-u2i)/(2*xl)",
        "port_j2i = (u2r-port_u2r_in)/(2*xl)",
        "port_jdr = sqrt(3)/2*(port_j1i-port_j2i)",
        "port_jdi = sqrt(3)/2*(port_j2r-port_j1r)",
        "port_jsr = -0.5*(port_j1r+port_j2r)",
        "port_jsi = -0.5*(port_j1i+port_j2i)",
        "port_ma = sqr(port_j1r+port_j2r)+sqr(port_j1i+port_j2i)",
        "port_mb = sqr(port_jsr+port_jdr)+sqr(port_jsi+port_jdi)",
        "port_mc = sqr(port_jsr-port_jdr)+sqr(port_jsi-port_jdi)",
        "port_peak = sqrt(max(1e-12,max(port_ma,max(port_mb,port_mc))))",
        f"port_cap = ImaxF-{guard:.12g}",
    ]
    if knee:
        # Keep a finite radial derivative above the knee without exceeding
        # the ceiling. This can improve the network Jacobian in saturation.
        equations += [
            f"port_start = port_cap-{knee:.12g}",
            "port_excess = max(0,port_peak-port_start)",
            f"port_lim = min(port_peak,port_cap-{knee:.12g}/(1+port_excess/{knee:.12g}))",
            "port_scale = port_lim/port_peak",
        ]
    else:
        equations += ["port_scale = min(1,port_cap/port_peak)"]
    equations += [
        "u1r_in = ur-xl*port_scale*port_j1i",
        "u1i_in = ui+xl*port_scale*port_j1r",
        "u2r_in = u2r-2*xl*port_scale*port_j2i",
        "u2i_in = u2i+2*xl*port_scale*port_j2r",
    ]
    block.sAddEquat=equations
    return dict(terminal_projection=True, terminal_guard_pu=guard, terminal_soft_knee_pu=knee)
