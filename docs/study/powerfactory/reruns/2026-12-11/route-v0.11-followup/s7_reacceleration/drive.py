"""S7 native RMS reacceleration on the Fig. 5.2-7 feeder and motor configurations."""

import argparse
import cmath
import csv
import gzip
from itertools import product
import json
import math
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from native_support import (
    WEEK1, create_block, engine, execute, fault, initialize_group, load_module,
    longest_duration, regularize_circle, reset_events, run_rms, switch, template, turn_on_gfm, write_json,
)

STATES = ("I01_ES2", "Iopen_ES2", "I01_2ESS")
EVENTS = {
    "FX1_3ph": ("X1", "FX1", 0.26, 0, "sym", (1, 2)),
    "FX1_2ph": ("X1", "FX1", 0.26, 1, "unsym", (1, 2)),
    "LF2_3ph": ("F2", "BC10", 0.66, 0, "sym", (1,)),
}
ON = 0.5


def check_run(rows, off, healthy, two_segments):
    post = [row for row in rows if row["time_s"] >= off]
    tail = [row for row in rows if row["time_s"] >= rows[-1]["time_s"] - 0.5]
    monitored = (1, 2) if two_segments else (1,)
    v_gate = {}
    jointly_over = {}
    for side in healthy:
        if side not in monitored:
            continue
        key = f"L{side}_voltage_pu"
        v_gate[f"L{side}"] = longest_duration(post, lambda r: r[key] < 0.42)
        jointly_over[f"LF{side}"] = longest_duration(
            post, lambda r: r[key] < 0.42 and r[f"LF{side}_current_ka"] >= 0.370
        )
    if two_segments and 2 in healthy:
        jointly_over["BC10"] = longest_duration(
            post, lambda r: r["L2_voltage_pu"] < 0.42 and r["BC10_current_ka"] >= 0.410
        )
    trip = max(max(r[k] for k in r if k.endswith("_trip")) for r in rows)
    speeds = {f"motor{s}": min(r[f"motor{s}_speed_pu"] for r in tail)
              for s in healthy if s in monitored}
    return {"fault_current_peak_ka": {
                key: max(r[key] for r in rows if ON <= r["time_s"] <= off)
                for key in rows[0] if key.endswith("_current_ka")},
            "voltage_below_042_after_clear_s": v_gate,
            "post_clear_joint_voltage_current_endurance_s": jointly_over,
            "healthy_motor_min_tail_speed_pu": speeds, "pcs_trip": trip,
            "passes_study_gate": trip == 0 and all(q < 0.4 for q in jointly_over.values())
            and all(n >= 0.90 for n in speeds.values())}


def breaker_for(grid, line, name):
    live = line.bus1.GetParent()
    node = grid.CreateObject("ElmTerm", f"{name}_internal")
    node.uknom = live.uknom
    line.bus1 = node.CreateObject("StaCubic", line.loc_name)
    cb = grid.CreateObject("ElmCoup", name)
    cb.bus1 = live.CreateObject("StaCubic", name)
    cb.bus2 = node.CreateObject("StaCubic", "breaker")
    cb.on_off = 1
    return cb


def customer_switch(grid, device, name):
    source = device.bus1.GetParent()
    node = grid.CreateObject("ElmTerm", name + "_load_bus")
    node.uknom = source.uknom
    device.bus1 = node.CreateObject("StaCubic", name + "_load")
    relay = grid.CreateObject("ElmCoup", name)
    relay.bus1 = source.CreateObject("StaCubic", name + "_supply")
    relay.bus2 = node.CreateObject("StaCubic", name + "_contact")
    relay.on_off = 1
    return relay


def configure(app, pf, stock, builder, motor_code, motor_type, state, share, tag, exponent, mode, log,
              mitigation, regularized=False):
    label = f"S7_{state}_{share.replace('.', 'p')}_J{tag:g}_N{exponent:g}_{mode}"
    project, buses, lines, sources, topology = builder.build(app, "S7", label)
    grid, = [g for g in app.GetCalcRelevantObjects("*.ElmNet") if g.loc_name == label]
    bc, = grid.GetContents("BC10.ElmCoup", 0)
    two_segments = state != "Iopen_ES2"
    bc.on_off = int(two_segments)
    fx = breaker_for(grid, lines["FX1"], "FX1_cut")
    equipment = app.GetProjectFolder("equip")
    feeder = math.sqrt(3) * 10.5 * 245.7 / 1000 * motor_code.POWER_FACTOR
    motor_kw = 2500.0 if share == "base" else float(share) * feeder * motor_code.EFFICIENCY * 1000
    motors = {}
    for i in (1, 2) if two_segments else (1,):
        motors[i] = motor_code.make_motor(grid, equipment, buses[f"F{i}"], buses[f"X{i}"], i,
                                          motor_kw, tag, exponent, feeder, motor_type)
    # Preserve the isolated second section as a de-energized topology in Iopen_ES2.
    for obj in sources.values():
        obj.outserv = 1
    live = ("ESS2", "ESS1") if state == "I01_2ESS" else ("ESS2",)
    block = create_block(app)
    if regularized:
        regularize_circle(block)
    execute(app, pf, "BlkDef.Check", block.Check, log)
    devices = {}
    for tag_name in live:
        obj = sources[tag_name]
        ref = tag_name == "ESS2"
        obj.outserv, obj.ip_ctrl = 0, int(ref)
        obj.pgini = (2 if two_segments else 1) * feeder / len(live)
        obj.av_mode, obj.usetp = ("constv" if ref else "constq"), 1.0
        devices[tag_name] = turn_on_gfm(app, grid, stock, block, obj, tag_name)
    breakers = {"FX1": fx, "BC10": bc}
    if mitigation is not None:
        for i, (motor, _, residual) in motors.items():
            breakers[f"static{i}"] = customer_switch(grid, residual, f"Study_shed_static_{i}")
            if mitigation == "staged":
                breakers[f"motor{i}"] = customer_switch(grid, motor, f"Study_motor_contactor_{i}")
    return project, buses, lines, motors, devices, breakers, topology


def channels_for(buses, lines, motors, devices, breakers, asym):
    voltage = "m:u1" if asym else "m:u"
    current = "m:I1:bus1" if asym else "m:I:bus1"
    channels = []
    for i, (motor, _, _) in motors.items():
        channels += [(buses[f"L{i}"], voltage, f"L{i}_voltage_pu"),
                     (lines[f"LF{i}"], current, f"LF{i}_current_ka"),
                     (motor, "s:speed", f"motor{i}_speed_pu"),
                     (motor, current, f"motor{i}_current_ka")]
        if asym:
            for job in "ABC":
                channels += [(buses[f"L{i}"], f"m:u:{job}", f"L{i}_{job}_u"),
                             (buses[f"L{i}"], f"m:phiu:{job}", f"L{i}_{job}_angle"),
                             (lines[f"LF{i}"], f"m:I:bus1:{job}", f"LF{i}_{job}_i")]
    if 2 in motors:
        channels.append((breakers["BC10"], current, "BC10_current_ka"))
        if asym:
            channels += [(breakers["BC10"], f"m:I:bus1:{job}", f"BC10_{job}_i") for job in "ABC"]
    for label, (conv, port, ctl, _) in devices.items():
        channels += [(port, voltage, f"{label}_voltage_pu"), (conv, current, f"{label}_current_ka"),
                     (ctl, "s:f_hz", f"{label}_frequency_hz"), (ctl, "s:trip", f"{label}_trip")]
        if asym:
            channels += [(conv, f"m:I:bus1:{job}", f"{label}_{job}_i") for job in "ABC"]
    return channels


def phase_metrics(rows, sides, devices):
    tags = [*(f"LF{i}" for i in sides), *devices, *(["BC10"] if 2 in sides else [])]
    for row in rows:
        for i in sides:
            a, b, c = [cmath.rect(row[f"L{i}_{p}_u"], math.radians(row[f"L{i}_{p}_angle"])) for p in "ABC"]
            row[f"L{i}_posseq_voltage_pu"] = row[f"L{i}_voltage_pu"]
            row[f"L{i}_voltage_pu"] = min(abs(a - b), abs(b - c), abs(c - a)) / math.sqrt(3)
        for tag in tags:
            row[f"{tag}_posseq_current_ka"] = row[f"{tag}_current_ka"]
            row[f"{tag}_current_ka"] = max(row[f"{tag}_{p}_i"] for p in "ABC")
    for i in sides:
        presag = rows[0][f"L{i}_voltage_pu"]
        assert 0.85 <= presag <= 1.15, (i, presag)


def save_wave(path, wave):
    with gzip.open(path, "wt", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(wave[0]))
        writer.writeheader()
        writer.writerows(wave)


def event_case(app, pf, name, setup, mode, report, step, stop, mitigation):
    target, breaker, clearing, code, network, healthy = EVENTS[name]
    project, buses, lines, motors, devices, breakers, _ = setup
    ldf, events = (app.GetFromStudyCase(k) for k in ("ComLdf", "IntEvt"))
    for route in breakers.values():
        route.on_off = int(route.loc_name != "BC10" or 2 in motors)
    reset_events(events)
    native = report["native_commands"]
    execute(app, pf, "ComLdf", ldf.Execute, native)
    assert app.IsLdfValid()
    report["controller_parameters"] = initialize_group(devices, mode)
    shc = fault(events, "Apply_short_circuit", buses[target], ON, code)
    off = ON + clearing
    switch(events, f"Open_{breaker}", breakers[breaker], off, False)
    fault(events, "Clear_short_circuit", buses[target], off + 0.001, 4)
    report["event"] = {"target": target, "native_fault_code": shc.i_shc, "on_s": ON, "open_s": off,
                       "clear_s": off + 0.001, "opened": breaker, "network": network}
    if mitigation is not None:
        # A static load behind the opened FX1 branch is already isolated.
        live_static = [i for i in healthy if i in motors and (target != "X1" or i != 1)]
        for i in live_static:
            switch(events, f"Cut_study_static_{i}", breakers[f"static{i}"], off + 0.02, False)
        report["trial_shed_mw"] = sum(motors[i][2].plini for i in live_static)
        if mitigation == "staged":
            restart = [i for i in healthy if i in motors]
            for j, i in enumerate(restart):
                contactor = breakers[f"motor{i}"]
                open_at = off + 0.25 + 2.1 * j
                switch(events, f"Open_motor_{i}", contactor, open_at, False)
                switch(events, f"Restore_motor_{i}", contactor, open_at + 1.55, True)
            report["sequentially_restored_motors"] = restart
    channels = channels_for(buses, lines, motors, devices, breakers, network == "unsym")
    rows = run_rms(app, pf, report["case"], events, channels, stop, native, step=step, net=network)
    if network == "unsym":
        phase_metrics(rows, motors.keys(), devices.keys())
    report["rows"] = len(rows)
    report["metrics"] = check_run(rows, off, healthy, 2 in motors)
    return rows


def motor_inputs(workspace):
    basis = workspace / "outputs/tr4_week1/source"
    prior = basis / "verified_route_v02"
    geometry = load_module("s7_builder", prior / "schemes_pf/run_native.py")
    geometry.INPUT = basis / "workflow_231e9ff/cases/tr4-typical"
    geometry.CASES = basis / "cases_db74192/projects/tr4-typical"
    motor = load_module("d7_preparation", WEEK1 / "d7_motor_prep/run_native.py")
    archive = json.loads((prior / motor.DELIVERED_TYPE).read_text(encoding="utf-8-sig"))
    motor_type = {**archive["native_type"], **archive["rms_equivalent"], **archive["effective_type"]}
    return geometry, motor, motor_type


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("pf_root", type=Path)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("--output", type=Path, default=HERE)
    parser.add_argument("--state", action="append", choices=STATES)
    parser.add_argument("--mode", action="append", choices=("A1", "B1"))
    parser.add_argument("--event", action="append", choices=EVENTS)
    parser.add_argument("--base-only", action="store_true")
    parser.add_argument("--step", type=float, default=0.005)
    parser.add_argument("--mitigation", choices=("static", "staged"))
    parser.add_argument("--failed-from", type=Path)
    args = parser.parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")
    output = args.output.resolve()
    trace_dir = output / "traces"
    trace_dir.mkdir(parents=True, exist_ok=True)
    variants = (
        product(("base",), (1.0,), (0.0,)) if args.base_only
        else product(("base", "0.3", "0.9"), (1.0, 3.0), (0.0, 2.0))
    )
    designs = [(state, *variant, mode) for variant in variants
               for state, mode in product(args.state or STATES, args.mode or ("A1", "B1"))]
    failed_cases = None
    if args.failed_from is not None:
        source = json.loads(args.failed_from.read_text(encoding="utf-8"))
        failed_cases = {(tuple(row["design"]), row["fault_case"]) for row in source["cases"]
                        if "metrics" in row and not row["metrics"]["passes_study_gate"]}
        designs = [design for design in designs if any((design, name) in failed_cases
                                                      for name in (args.event or EVENTS))]
    audit = {"step_s": args.step, "mitigation": args.mitigation, "setups": [], "cases": []}
    with engine(args.pf_root.resolve(), args.runtime.resolve(), "s7_rms_") as (app, pf, db):
        audit["workspace"] = str(db)
        geometry, motor, motor_type = motor_inputs(args.workspace.resolve())
        stock = template(app)
        for design in designs:
            state, share, tag, exponent, mode = design
            prefix = f"{state}_{share.replace('.', 'p')}_J{tag:g}_N{exponent:g}_{mode}"
            setup_log = {"design": design, "native_commands": []}
            audit["setups"].append(setup_log)
            try:
                setup = configure(app, pf, stock, geometry, motor, motor_type, *design,
                                  setup_log["native_commands"], args.mitigation)
            except (AssertionError, AttributeError, RuntimeError, ValueError, TypeError, StopIteration) as exc:
                setup_log["error"] = repr(exc)
                print(prefix, "setup", repr(exc), flush=True)
                if app.GetActiveProject():
                    app.GetActiveProject().Deactivate()
                write_json(output / "native.json", audit)
                continue
            for name in args.event or EVENTS:
                if failed_cases is not None and (design, name) not in failed_cases:
                    continue
                combined = f"{prefix}_{name}"
                report = {"case": combined, "design": design, "fault_case": name, "native_commands": []}
                audit["cases"].append(report)
                if state == "Iopen_ES2" and name.startswith("LF2"):
                    report["not_energized"] = True
                    continue
                try:
                    wave = event_case(app, pf, name, setup, mode, report, args.step, 8.0, args.mitigation)
                    save_wave(trace_dir / f"{combined}.csv.gz", wave)
                    print(combined, report["metrics"]["passes_study_gate"], flush=True)
                except (AssertionError, AttributeError, RuntimeError, ValueError, TypeError, StopIteration) as exc:
                    report["error"] = repr(exc)
                    print(combined, repr(exc), flush=True)
            setup[0].Deactivate()
            write_json(output / "native.json", audit)
    if any("error" in d for d in audit["setups"] + audit["cases"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
