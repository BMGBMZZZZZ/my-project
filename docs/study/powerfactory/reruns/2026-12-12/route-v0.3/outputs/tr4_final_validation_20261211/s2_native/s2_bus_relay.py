"""PF RMS phase-current bus differential and switch-event logic."""


def attr_table(obj):
    result = {}
    for name in dir(obj):
        if name.startswith("_") or not obj.HasAttribute(name):
            continue
        try:
            value = obj.GetAttribute(name)
            unit = obj.GetAttributeUnit(name)
            description = obj.GetAttributeDescription(name)
        except (TypeError, RuntimeError, AttributeError):
            continue
        result[name] = [str(value), str(unit), str(description)]
    return result


def inspect_metadata(bank, devices):
    tag, device = next(iter(devices.items()))
    gfm, = bank.grid.GetContents("GFM_frame_" + tag + ".ElmComp", 0)
    frame = gfm.typ_id
    current, = [x for x in gfm.pelm if x and x.GetClassName() == "StaImea"]
    sct, = frame.GetContents("Current measurement.BlkSlot", 0)
    logic, = frame.GetContents("Grid-forming control.BlkSlot", 0)
    dsl = bank.grid.CreateObject("ElmDsl", "S2_event_probe")
    target = bank.breakers["BC35"]
    event = dsl.CreateObject("EvtSwitch", "ProbeLocalEvent")
    if event:
        event.p_target = target
    details = {
        "measurement": attr_table(current),
        "measurement_slot": attr_table(sct),
        "logic_slot": attr_table(logic),
        "comp": attr_table(gfm),
        "frame": attr_table(frame),
        "breaker": attr_table(target),
        "local_event": attr_table(event) if event else None,
        "sim": attr_table(bank.app.GetFromStudyCase("ComSim")),
        "trafo": attr_table(bank.trafo["T1"]),
        "connection_source": attr_table(device[0]),
    }
    dsl.Delete()
    return details



CURRENT_OUTPUTS = "ir,ii,i2r,i2i,i0r,i0i"
SEQUENCES = ("r1", "i1", "r2", "i2", "r0", "i0")


def _slot(frame, donor, name, order, sin=None, sout=None):
    slot = frame.AddCopy(donor, name)
    slot.order = order
    if sin is not None:
        slot.sInput = [sin] if sin else []
    if sout is not None:
        slot.sOutput = [sout] if sout else []
    return slot


def _input_cubicle(measurement, cubicle, location_attr):
    measurement.SetAttribute(location_attr, cubicle)
    if measurement.GetAttribute(location_attr) != cubicle:
        raise ValueError("Current measurement did not bind to the zone-side cubicle")


def create_relay(bank, devices, case_name, variant, failed, log, setting):
    """Wire actual zone CTs and internal DSL switch events for the study copy."""
    from run_native_bench import signal

    app = bank.app
    model_folder = app.GetProjectFolder("blk")
    tag = next(iter(devices))
    gfm, = bank.grid.GetContents(f"GFM_frame_{tag}.ElmComp", 0)
    gfm_frame = gfm.typ_id
    current_slot, = gfm_frame.GetContents("Current measurement.BlkSlot", 0)
    controller_slot, = gfm_frame.GetContents("Grid-forming control.BlkSlot", 0)
    current, = [obj for obj in gfm.pelm if obj and obj.GetClassName() == "StaImea"]

    frame = model_folder.AddCopy(gfm_frame, f"S2_87B_frame_{case_name}")
    for child in frame.GetContents("*.BlkSig", 0) + frame.GetContents("*.BlkSlot", 0):
        child.Delete()
    frame.sInput = []
    frame.sOutput = []

    control_type = model_folder.CreateObject("BlkDef", f"S2_87B_logic_{case_name}")
    comp = bank.grid.CreateObject("ElmComp", f"S2_87B_Composite_{case_name}")
    control = comp.CreateObject("ElmDsl", f"S2_87B_{case_name}")

    joined = bool(bank.breakers["BC35"].on_off)
    zones = {side: sorted(tag for tag in bank.incidents(side) if bank.breakers[tag].on_off)
             for side in ("S1", "S2")}
    measurements = []
    indices = {}
    for side, tags in zones.items():
        for tag in tags:
            key = (side, tag)
            indices[key] = index = len(measurements)
            breaker = bank.breakers[tag]
            cubicle = breaker.bus1 if breaker.bus1.GetParent() == bank.buses[side] else breaker.bus2
            # StaImea is hosted by the study grid and is attached to each actual cubicle.
            measurement = comp.AddCopy(current, f"S2CT_{case_name}_{side}_{tag}")
            _input_cubicle(measurement, cubicle, setting["location_attr"])
            measurement.SetAttribute(setting["scale_attr"], setting["scale_val"])
            if "base_attr" in setting:
                measurement.SetAttribute(setting["base_attr"], setting["base_val"])
            outslot = _slot(frame, current_slot, f"CT{index}", index + 1, "", CURRENT_OUTPUTS)
            measurements.append((measurement, outslot))

    inputs = [f"ct{index}_{component}" for index, _ in enumerate(measurements) for component in SEQUENCES]
    outputs = ("trip1", "trip2", "backup", "failure", "id1", "id2", "idCheck", "iFailed")
    control_slot = _slot(frame, controller_slot, "Protection", 0, ",".join(inputs), ",".join(outputs))
    control_slot.filtmod = "ElmDsl"
    for index, (_, outslot) in enumerate(measurements):
        for j in range(6):
            signal(frame, f"CT{index}_{j}", outslot, control_slot, j, 6 * index + j)

    lines = []
    for index, _ in enumerate(measurements):
        prefix = f"ct{index}"
        r1, i1, r2, i2, r0, i0 = (f"{prefix}_{k}" for k in SEQUENCES)
        for phase, real, imag in (
            ("A", f"{r1}+{r2}+{r0}", f"{i1}+{i2}+{i0}"),
            ("B", f"{r0}-0.5*({r1}+{r2})+0.866025403784*({i1}-{i2})",
                  f"{i0}-0.5*({i1}+{i2})+0.866025403784*({r2}-{r1})"),
            ("C", f"{r0}-0.5*({r1}+{r2})-0.866025403784*({i1}-{i2})",
                  f"{i0}-0.5*({i1}+{i2})-0.866025403784*({r2}-{r1})"),
        ):
            suffix = f"{prefix}_{phase}"
            lines.extend([f"{suffix}r = {real}", f"{suffix}i = {imag}",
                          f"{suffix}m = sqrt(max(1e-15,sqr({suffix}r)+sqr({suffix}i)))"])

    groups = {"1": [indices["S1", tag] for tag in zones["S1"]],
              "2": [indices["S2", tag] for tag in zones["S2"]],
              "Check": [index for (_, tag), index in indices.items() if tag != "BC35"]}
    for name, group in groups.items():
        for phase in "ABC":
            var = f"{name}{phase}"
            xr = "+".join(f"ct{k}_{phase}r" for k in group)
            xi = "+".join(f"ct{k}_{phase}i" for k in group)
            xm = "+".join(f"ct{k}_{phase}m" for k in group)
            lines += [f"id{var} = sqrt(max(1e-15,sqr({xr})+sqr({xi})))",
                      f"res{var} = 0.5*({xm})",
                      f"margin{var} = id{var}-max(0.100,0.20*res{var})"]
        lines += [f"id{name} = max(id{name}A,max(id{name}B,id{name}C))",
                  f"p{name} = max(margin{name}A,max(margin{name}B,margin{name}C))"]

    m1 = "min(p1,min(-p2,pCheck))" if joined else "p1"
    m2 = "min(p2,min(-p1,pCheck))" if joined else "p2"
    if variant == "refusal":
        lines.extend(["trip1 = 0", "trip2 = 0",
                      f"backup = picdro({'pCheck' if joined else 'max(p1,p2)'}>0,0.23,0)"])
    else:
        lines.extend([f"trip1 = picdro({m1}>0,0.03,0)",
                      f"trip2 = picdro({m2}>0,0.03,0)", "backup = 0"])

    active = "min(1,trip1+trip2)"
    if failed:
        sides = tuple(k for k in indices if k[1] == failed)
        idx = indices[sides[0]]
        lines += [f"iFailed = max(ct{idx}_Am,max(ct{idx}_Bm,ct{idx}_Cm))",
                  f"armed = flipflop({active}>0.5,0)",
                  "failure = picdro(min(armed-0.5,iFailed-0.020)>0,0.25,0)"]
    else:
        lines.extend(["iFailed = 0", "failure = 0"])

    # Event templates are local to the DSL instance and never preset to run.
    # PF creates a study event only when its corresponding measured trigger fires.
    def event_group(label, trigger, members):
        for tag in sorted(set(members)):
            name = f"{label}_{tag}"
            event = control.CreateObject("EvtSwitch", name)
            if not event:
                raise RuntimeError("PowerFactory did not create local switch event " + name)
            event.p_target = bank.breakers[tag]
            event.i_switch = 0
            event.time = 0.0
            if "opening_mode" in setting:
                event.i_open = setting["opening_mode"]
            delay = setting.get("dsl_event_delay_s", .060)
            lines.append(f"event(1,{trigger}-0.5,'name={name} dtime={delay:g}')")
    event_group("Trip1", "trip1", set(zones["S1"]) - {failed})
    event_group("Trip2", "trip2", set(zones["S2"]) - {failed})
    if variant == "refusal":
        event_group("Independent", "backup", set(zones["S1"]) | set(zones["S2"]))
    if failed == "BC35":
        event_group("BF_From_One", "failure*trip1", set(zones["S2"]) - {"BC35"})
        event_group("BF_From_Two", "failure*trip2", set(zones["S1"]) - {"BC35"})
    elif failed:
        event_group("BF_Remote", "failure", {"REMOTE_" + failed})

    for key in outputs:
        lines.insert(0, f"inc({key}) = 0")
    control_type.sInput = [",".join(inputs)]
    control_type.sOutput = [",".join(outputs)]
    control_type.sAddEquat = lines
    control.typ_id = control_type
    comp.typ_id = frame
    comp.SlotUpdate()
    comp.pelm = [control] + [item[0] for item in measurements]
    log["dsl_slots"] = [obj.loc_name if obj else None for obj in comp.pelm]
    log["dsl_events_in_control"] = [obj.loc_name for obj in control.GetContents("*.EvtSwitch", 0)]
    log["number_of_cts"] = len(measurements)
    return control, control_type, comp, [item[0] for item in measurements], groups
