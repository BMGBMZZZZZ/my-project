"""Reproduce S7 stall, then test clearing time and motor contactor actions."""

import argparse
from itertools import product
import math
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
BASELINE = HERE.parents[1] / "route-v0.11-followup"
sys.path.insert(0, str(BASELINE / "s7_reacceleration"))
import drive
from drive import (
    EVENTS, ON, channels_for, check_run, configure, engine, execute, fault,
    initialize_group, motor_inputs, phase_metrics, reset_events, save_wave,
    switch, template, write_json,
)
from native_support import monitor, read_wave


def with_continuous_limit(app, command_cap=False):
    block = original_create_block(app)
    substitutions = {
        "iq_cap = sqrt(max(0,sqr(ImaxSS)-sqr(id_ss)))":
            "iq_cap = sqrt(max(1e-12,sqr(ImaxSS)-sqr(id_ss)))",
        "io_r = select(u<0.85,scale*ir,c*id_ss-s*iq_ss)":
            "wl = lim((u-0.80)/0.15,0,1)\nws = sqr(wl)*(3-2*wl)\nio_r = (1-ws)*scale*ir+ws*(c*id_ss-s*iq_ss)",
        "io_i = select(u<0.85,scale*ii,s*id_ss+c*iq_ss)":
            "io_i = (1-ws)*scale*ii+ws*(s*id_ss+c*iq_ss)",
    }
    if command_cap:
        substitutions.update({
            "e = e0 + mq*(q0-qq)": "e = lim(e0 + mq*(q0-qq),0.85,1.15)",
            "u1r_in = ur-xl*io_i*(1-trip)":
                "er_cmd = ur-xl*io_i\nei_cmd = ui+xl*io_r\ncmd_gain = min(1,1.15/sqrt(max(1e-12,sqr(er_cmd)+sqr(ei_cmd))))\nu1r_in = select(trip>0.5,ur,cmd_gain*er_cmd)",
            "u1i_in = ui+xl*io_r*(1-trip)": "u1i_in = select(trip>0.5,ui,cmd_gain*ei_cmd)",
        })
    equations = list(block.sAddEquat)
    assert all(equations.count(line) == 1 for line in substitutions)
    block.sAddEquat = [new for line in equations for new in substitutions.get(line, line).splitlines()]
    return block


original_create_block = drive.create_block


def unique_projects(geometry):
    build = geometry.build
    created = 0

    def unique(app, scheme, label):
        nonlocal created
        created += 1
        name = f"{label}_{created}"
        setup = build(app, scheme, name)
        grid, = [net for net in app.GetCalcRelevantObjects("*.ElmNet") if net.loc_name == name]
        grid.loc_name = label
        return setup

    geometry.build = unique


def acquire(app, pf, tag, diagram_type, report, events, channels, step):
    inc = app.GetFromStudyCase("ComInc")
    sim = app.GetFromStudyCase("ComSim")
    inc.iopt_sim, inc.iopt_net = "rms", diagram_type
    inc.dtgrd, inc.iopt_adapt, inc.tstart = step, 0, 0.
    inc.p_event, sim.tstop = events, 8.
    if report.get("iteration_ceiling"):
        for key in ("itrlx", "itrmx", "itrmxint"):
            inc.SetAttribute(key, max(inc.GetAttribute(key), report["iteration_ceiling"]))
    report["solver_iterations"] = {key: inc.GetAttribute(key) for key in ("itrlx", "itrmx", "itrmxint")}
    sheet = monitor(app, inc, f"RMS_{tag}", channels)
    vector = app.GetActiveStudyCase().CreateObject("IntVec", f"V_{tag}")
    log = report["native_commands"]
    try:
        execute(app, pf, "ComInc", inc.Execute, log)
        try:
            execute(app, pf, "ComSim", sim.Execute, log)
        except RuntimeError as exc:
            report["error"] = str(exc)
        report["nonconvergence_warning"] = any("不收敛" in line or "not converg" in line.lower()
                                               for line in (app.GetOutputWindow().GetContent(pf.OutputWindow.MessageType.Warn) or []))
        try:
            rows = read_wave(sheet, channels, vector)
        except (AssertionError, RuntimeError) as exc:
            report["result_error"] = str(exc)
            return []
        report["end_s"] = rows[-1]["time_s"]
        if abs(report["end_s"] - 8.) > step + 1e-8:
            report.setdefault("error", "RMS did not reach 8 s.")
        return rows
    finally:
        vector.Delete()
        sheet.Delete()


def motor_events(events, profile, report, motors, breakers, healthy, off):
    if profile in ("base", "highJ", "static") or profile.startswith(("clear", "torque", "mdm")):
        return
    side = max(i for i in healthy if i in motors)
    if profile.startswith("dual") and len(healthy) == 2 and 2 in motors:
        order = (side, 1)
    elif profile.startswith("first"):
        order = (1,)
    else:
        order = (side,)
    for index, i in enumerate(order):
        opens = off + 0.005 + index * 0.01 if "off" in profile else ON + 0.04 + index * 0.01
        closes = off + 1.25 + 2.0 * index
        device = motors[i][0] if "direct" in profile else breakers[f"motor{i}"]
        switch(events, f"Drop_M{i}", device, opens, False)
        switch(events, f"Start_M{i}", device, closes, True)
        report.setdefault("motor_actions", []).append({"side": i, "object": device.GetClassName(),
                                                      "open_s": opens, "close_s": closes})


def calibrate_mdmlp(app, pf, events, motors, network, report):
    inc = app.GetFromStudyCase("ComInc")
    inc.iopt_sim, inc.iopt_net = "rms", network
    inc.dtgrd, inc.iopt_adapt, inc.tstart = report["step_s"], 0, 0.
    inc.p_event = events
    channels = [(asm, "c:xmt", f"torque_{i}") for i, (asm, _, _) in motors.items()]
    sheet = monitor(app, inc, "Calibrate_driven_load", channels)
    try:
        execute(app, pf, "ComInc calibration", inc.Execute, report["native_commands"])
        values = {}
        for i, (asm, _, _) in motors.items():
            torque = asm.GetAttribute("c:xmt")
            speed = asm.GetAttribute("s:speed")
            assert math.isfinite(torque) and 0 < torque < 2.0 and 0.8 < speed < 1.1, (i, torque, speed)
            values[str(i)] = {"preload_torque_pu": torque, "initialized_speed_pu": speed,
                              "event_coefficient": torque / speed ** report["exponent"]}
        return values
    finally:
        sheet.Delete()


def torque_events(events, profile, report, motors, off):
    if not profile.startswith(("torque", "mdm")):
        return
    variable = "xmdm" if profile.startswith("torque") else "mdmlp"
    after_isolation = profile.endswith("post")
    synchronized_unload = profile.endswith("syncpost")
    multiplier = float(profile.removesuffix("syncpost").removesuffix("post").removeprefix("torque").removeprefix("mdm")) / 100
    for i, (asm, _, _) in motors.items():
        if after_isolation and i not in report["healthy"]:
            continue
        first = off + 0.020 if after_isolation else ON + 0.045
        calibrated = report.get("mechanical_calibration", {}).get(str(i), {})
        nominal = calibrated.get("event_coefficient", asm.GetAttribute("mdmlp"))
        assert isinstance(nominal, (int, float)) and nominal > 0, nominal
        for j, (moment, target) in enumerate(((first, multiplier), (off + 1.2, 0.55),
                                              (off + 1.7, 0.75), (off + 2.2, 1.0))):
            change = events.CreateObject("EvtParam", f"Motor{i}_torque_{j}")
            delay = 0. if synchronized_unload and j == 0 else 0.06 * (i - 1)
            change.p_target, change.time = asm, moment + delay
            change.variable, change.value = variable, f"{target * nominal:.10g}"
        report.setdefault("torque_actions", {})[str(i)] = {"field": variable, "restored_parameter": nominal,
                                                           "runback_fraction": multiplier, "unload_s": first + (0. if synchronized_unload else 0.06 * (i - 1))}


def simulate(app, pf, geometry, motor, motor_type, stock, report):
    state, mode, event, profile, step = (report[key] for key in ("state", "mode", "fault", "profile", "step_s"))
    relay_layout = "staged" if profile not in ("base", "highJ") and not profile.startswith(("clear", "torque", "mdm")) else None
    setup = configure(app, pf, stock, geometry, motor, motor_type, state, report["share"],
                      3. if profile == "highJ" else 1., report["exponent"], mode, report["native_commands"], relay_layout)
    project, buses, lines, motors, devices, breakers, _ = setup
    try:
        target, breaker, duration, code, network, healthy = EVENTS[event]
        ldf, events = (app.GetFromStudyCase(k) for k in ("ComLdf", "IntEvt"))
        reset_events(events)
        execute(app, pf, "ComLdf", ldf.Execute, report["native_commands"])
        report["controller_parameters"] = initialize_group(devices, mode)
        if profile.startswith("clear"):
            duration = float(profile[5:]) / 1000
        off = ON + duration
        report.update({"on_s": ON, "open_s": off, "clear_s": off + 0.001, "fault_duration_s": duration,
                       "healthy": [i for i in healthy if i in motors]})
        if profile.startswith("mdm"):
            report["mechanical_calibration"] = calibrate_mdmlp(app, pf, events, motors, network, report)
        fault(events, "Apply_short_circuit", buses[target], ON, code)
        switch(events, f"Open_{breaker}", breakers[breaker], off, False)
        fault(events, "Clear_short_circuit", buses[target], off + 0.001, 4)
        if profile == "static" or "static" in profile:
            shed = [i for i in report["healthy"] if target != "X1" or i != 1]
            for i in shed:
                switch(events, f"Cut_residual_{i}", breakers[f"static{i}"], off + 0.012, False)
            report["shed_static_mw"] = sum(motors[i][2].plini for i in shed)
        motor_events(events, profile, report, motors, breakers, healthy, off)
        torque_events(events, profile, report, motors, off)
        channels = channels_for(buses, lines, motors, devices, breakers, network == "unsym")
        active = "m:Psum:bus1" if network == "unsym" else "m:P:bus1"
        reactive = "m:Qsum:bus1" if network == "unsym" else "m:Q:bus1"
        report["network"] = network
        for i, (asm, _, _) in motors.items():
            channels.extend([(buses[f"F{i}"], "m:u1" if network == "unsym" else "m:u", f"F{i}_voltage_pu"),
                             (asm, active, f"motor{i}_active_mw"),
                             (asm, reactive, f"motor{i}_reactive_mvar")])
        if report["torque_channels"]:
            for i, (asm, _, _) in motors.items():
                channels.extend([(asm, "c:xmt", f"motor{i}_shaft_load_torque_pu"),
                                 (asm, "s:xme", f"motor{i}_electrical_torque_pf_pu")])
        for label, (conv, port, ctl, _) in devices.items():
            channels.extend([(conv, active, f"{label}_active_mw"),
                             (conv, reactive, f"{label}_reactive_mvar"),
                             (ctl, "s:io_r", f"{label}_i_request_real_pu"),
                             (ctl, "s:io_i", f"{label}_i_request_imag_pu"),
                             (ctl, "s:e", f"{label}_emf_pu")])
            report.setdefault("nameplate_current_ka", {})[label] = conv.sgn / (math.sqrt(3) * port.uknom)
        if report.get("motor_actions") and not any(a["object"] == "ElmAsm" for a in report["motor_actions"]):
            for action in report["motor_actions"]:
                i = action["side"]
                branch = breakers[f"motor{i}"]
                channels.append((branch, "m:I:bus1", f"contactor{i}_current_ka"))
        rows = acquire(app, pf, report["case"], network, report, events, channels, step)
        if not rows:
            return
        if network == "unsym":
            phase_metrics(rows, motors, devices)
        for row in rows:
            for label, rating in report["nameplate_current_ka"].items():
                row[f"{label}_actual_current_pu"] = row[f"{label}_current_ka"] / rating
                row[f"{label}_requested_current_pu"] = math.hypot(row[f"{label}_i_request_real_pu"],
                                                                row[f"{label}_i_request_imag_pu"])
        save_wave(HERE / report["trace"], rows)
        report["fault_clear_motor_speed_pu"] = {
            key: min(rows, key=lambda row: abs(row["time_s"] - off))[key]
            for key in rows[0] if key.endswith("_speed_pu")
        }
        if report.get("error"):
            return
        report["metrics"] = check_run(rows, off, healthy, 2 in motors)
        tail = [row for row in rows if row["time_s"] >= 7.5]
        post = [row for row in rows if row["time_s"] > off + 0.05]
        report["terminal_checks"] = {
            "healthy_bus_max_after_clear_pu": max(row[f"L{i}_voltage_pu"] for row in post for i in report["healthy"]),
            "healthy_bus_min_tail_pu": min(row[f"L{i}_voltage_pu"] for row in tail for i in report["healthy"]),
            "actual_pcs_i_max_tail_pu": max(row[f"{label}_actual_current_pu"] for row in tail for label in devices),
            "healthy_min_motor_current_tail_ka": min(
                row[f"motor{i}_current_ka"] for row in tail for i in report["healthy"]),
        }
    finally:
        project.Deactivate()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("pf_root", type=Path)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("--profile", action="append", required=True)
    parser.add_argument("--mode", action="append", choices=("A1", "B1"))
    parser.add_argument("--fault", action="append", choices=EVENTS)
    parser.add_argument("--state", default="I01_ES2", choices=("I01_ES2", "Iopen_ES2"))
    parser.add_argument("--step", type=float, default=0.005)
    parser.add_argument("--label", required=True)
    parser.add_argument("--smooth", action="store_true")
    parser.add_argument("--torque-channels", action="store_true")
    parser.add_argument("--command-cap", action="store_true")
    parser.add_argument("--iteration-ceiling", type=int)
    parser.add_argument("--share", choices=("base", "0.3", "0.9"), default="base")
    parser.add_argument("--exponent", choices=(0.0, 2.0), type=float, default=0.)
    args = parser.parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")
    directory = HERE / args.label
    directory.mkdir(exist_ok=True)
    index = directory / "native.json"
    results = []
    if args.smooth or args.command_cap:
        drive.create_block = lambda app: with_continuous_limit(app, args.command_cap)
    with engine(args.pf_root.resolve(), args.runtime.resolve(), "s7_closure_") as (app, pf, db):
        geometry, motor, motor_type = motor_inputs(args.workspace.resolve())
        unique_projects(geometry)
        stock = template(app)
        for mode, event, profile in product(args.mode or ("B1",), args.fault or ("FX1_3ph",), args.profile):
            case = f"{args.state}_{mode}_{event}_{profile}"
            report = dict(case=case, state=args.state, mode=mode, fault=event, profile=profile,
                          native_commands=[], step_s=args.step, smooth_limiter=args.smooth,
                          share=args.share, exponent=args.exponent, torque_channels=args.torque_channels,
                          command_cap=args.command_cap, iteration_ceiling=args.iteration_ceiling,
                          trace=f"{args.label}/{case}.csv.gz")
            try:
                simulate(app, pf, geometry, motor, motor_type, stock, report)
            except (AssertionError, AttributeError, KeyError, RuntimeError, StopIteration, ValueError) as exc:
                report["error"] = repr(exc)
                if app.GetActiveProject() is not None:
                    app.GetActiveProject().Deactivate()
            results.append(report)
            write_json(index, {"workspace": str(db), "cases": results})
            print(case, report.get("error", report.get("metrics", {}).get("passes_study_gate")),
                  report.get("terminal_checks", {}), flush=True)


if __name__ == "__main__":
    main()
