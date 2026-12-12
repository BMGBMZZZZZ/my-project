"""Connect native converter negative-sequence voltage and a shared phase current limiter.

This candidate uses X1=0.10 pu and X2=0.20 pu. The nominal Y2/Y1 is
one-half before limiting. The RC-equivalent lag on voltage outputs models
finite inner-loop bandwidth and must be calibrated against converter data.
"""


def configure_sequence(app, conv, port, control, lag_s, positive_feedthrough=0., negative_feedthrough=0., ceiling_guard=0., voltage_change_filter_s=0.):
    if lag_s <= 0 or not (0 <= positive_feedthrough <= 1 and 0 <= negative_feedthrough <= 1):
        raise ValueError("Expected lag >0 and feedthrough between 0 and 1")
    if not 0 <= ceiling_guard < .02:
        raise ValueError("Current-guard magnitude must be in [0, 0.02) pu")
    from run_native_bench import signal

    grid = port.GetParent()
    name = conv.loc_name.removeprefix("GFM_")
    comp, = grid.GetContents(f"GFM_frame_{name}.ElmComp", 0)
    frame = comp.typ_id
    voltage, = frame.GetContents("Voltage measurement.BlkSlot", 0)
    regulator, = frame.GetContents("Grid-forming control.BlkSlot", 0)
    converter, = frame.GetContents("Converter.BlkSlot", 0)
    block = control.typ_id
    assignments = list(comp.pelm)
    old_equations = list(block.sAddEquat)
    assert "er_cmd = ur-xl*io_i" in old_equations
    cut = old_equations.index("er_cmd = ur-xl*io_i")
    equations = old_equations[:cut]
    block.sInput = [block.sInput[0]+",u2r,u2i"]
    block.sOutput = [block.sOutput[0]+",u2r_in,u2i_in"]
    block.sStates = [block.sStates[0]+",c1r,c1i,c2r,c2i"]
    equations += [
        "i2_req_r = -u2i/(2*xl)",
        "i2_req_i = u2r/(2*xl)",
        "g_sum_r = -0.5*(io_r+i2_req_r)",
        "g_sum_i = -0.5*(io_i+i2_req_i)",
        "g_diff_r = sqrt(3)/2*(io_i-i2_req_i)",
        "g_diff_i = sqrt(3)/2*(i2_req_r-io_r)",
        "g_a = sqr(io_r+i2_req_r)+sqr(io_i+i2_req_i)",
        "g_b = sqr(g_sum_r+g_diff_r)+sqr(g_sum_i+g_diff_i)",
        "g_c = sqr(g_sum_r-g_diff_r)+sqr(g_sum_i-g_diff_i)",
        f"g_bound = ImaxF+(ImaxSS-ImaxF)*ws-{ceiling_guard:g}*(1-ws)",
        "g_scale = min(1,g_bound/sqrt(max(1e-12,max(g_a,max(g_b,g_c)))))",
        "c1_target_r = ur-xl*g_scale*io_i*(1-trip)",
        "c1_target_i = ui+xl*g_scale*io_r*(1-trip)",
        "c2_target_r = u2r*(1-g_scale*(1-trip))",
        "c2_target_i = u2i*(1-g_scale*(1-trip))",
        "inc(c1r) = e0*cos(th0)", "inc(c1i) = e0*sin(th0)",
        "inc(c2r) = 0", "inc(c2i) = 0",
        f"c1r. = (c1_target_r-c1r)/{lag_s:g}",
        f"c1i. = (c1_target_i-c1i)/{lag_s:g}",
        f"c2r. = (c2_target_r-c2r)/{lag_s:g}",
        f"c2i. = (c2_target_i-c2i)/{lag_s:g}",
        f"u1r_in = {1-positive_feedthrough:g}*c1r+{positive_feedthrough:g}*c1_target_r",
        f"u1i_in = {1-positive_feedthrough:g}*c1i+{positive_feedthrough:g}*c1_target_i",
        f"u2r_in = {1-negative_feedthrough:g}*c2r+{negative_feedthrough:g}*c2_target_r",
        f"u2i_in = {1-negative_feedthrough:g}*c2i+{negative_feedthrough:g}*c2_target_i",
    ]
    if voltage_change_filter_s:
        # During a fast voltage change enable almost pure current limiting.
        # For steady requests use the proven 0.40 positive/zero negative
        # feedback without introducing an event with a scripted timestamp.
        block.sStates = [block.sStates[0]+",u_mem,u2_mem"]
        equations = equations[:-4] + [
            "inc(u_mem) = u",
            f"u_mem. = (u-u_mem)/{voltage_change_filter_s:g}",
            "u2_now = sqrt(sqr(u2r)+sqr(u2i))",
            "inc(u2_mem) = 0",
            f"u2_mem. = (u2_now-u2_mem)/{voltage_change_filter_s:g}",
            "u2_trigger = select(u2_now>0.02,max(0,u2_now-u2_mem),0)",
            "u_slew = lim((max(abs(u-u_mem),u2_trigger)-0.01)/0.07,0,1)",
            "u_fast = sqr(u_slew)*(3-2*u_slew)",
            f"fast1 = 0.4 + ({positive_feedthrough:g}-0.4)*u_fast",
            f"fast2 = {negative_feedthrough:g}*u_fast",
            "u1r_in = (1-fast1)*c1r+fast1*c1_target_r",
            "u1i_in = (1-fast1)*c1i+fast1*c1_target_i",
            "u2r_in = (1-fast2)*c2r+fast2*c2_target_r",
            "u2i_in = (1-fast2)*c2i+fast2*c2_target_i",
        ]
    block.sAddEquat = equations

    # Append scalar terminal signals without disturbing existing grouped U1.
    voltage.sOutput = [voltage.sOutput[0]+",u2r,u2i"]
    regulator.sInput = [regulator.sInput[0]+",u2r,u2i"]
    regulator.sOutput = block.sOutput
    converter.sInput = [converter.sInput[0]+",u2r_in,u2i_in"]
    signal(frame, "negative voltage real", voltage, regulator, 4, 3)
    signal(frame, "negative voltage imaginary", voltage, regulator, 5, 4)
    signal(frame, "negative internal real", regulator, converter, 5, 2)
    signal(frame, "negative internal imaginary", regulator, converter, 6, 3)
    comp.SlotUpdate()
    comp.pelm = assignments
    conv.iUseZsr = 0
    conv.r2 = 0.
    conv.x2 = .20
    assert conv.iSimModel == 2 and abs(conv.uk-.10*100) <= 1e-6
    return block, dict(lag_s=lag_s, feedthrough=positive_feedthrough, negative_feedthrough=negative_feedthrough, ceiling_guard=ceiling_guard, voltage_change_filter_s=voltage_change_filter_s, X1=conv.uk/100,
                       R2=conv.r2, X2=conv.x2, sequence_uses_series_reactor=bool(conv.iUseZsr))




