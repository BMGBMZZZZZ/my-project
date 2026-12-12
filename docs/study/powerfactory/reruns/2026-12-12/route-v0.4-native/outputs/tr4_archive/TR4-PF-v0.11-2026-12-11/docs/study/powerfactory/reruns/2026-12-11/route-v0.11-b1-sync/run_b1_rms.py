"""Run the TR4 B1 fault and small-disturbance checks in native PowerFactory RMS."""

import argparse
import math
import os
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
BASELINE = HERE.parents[1] / "2026-12-10" / "route-v0.11" / "d3_regfm"
sys.path.insert(0, str(BASELINE))
from check_native_dsl import PARAMS, create_block
from run_native_bench import KV, SB, XL, network, results, wire
from study_io import write_csv, write_json


# Columns are H (s), active-power feedback lag (s), integration step (s), and event.
CASES = {
    "fault_h2_20ms": (2.0, 0.020, 0.001, "fault"),
    "fault_h05_20ms": (0.5, 0.020, 0.001, "fault"),
    "fault_h2_10ms": (2.0, 0.010, 0.001, "fault"),
    "fault_h2_10ms_dt05": (2.0, 0.010, 0.0005, "fault"),
    "step_h2_20ms": (2.0, 0.020, 0.001, "small_load_step"),
    "step_h05_20ms": (0.5, 0.020, 0.001, "small_load_step"),
    "step_h2_10ms": (2.0, 0.010, 0.001, "small_load_step"),
}
FAULT_ON, FAULT_OFF = 0.5, 2.0
EXPORT_CASE = "fault_h2_10ms"


def run_command(app, pf, commands, label, execute):
    window = app.GetOutputWindow()
    window.Clear()
    status = execute()
    errors = list(window.GetContent(pf.OutputWindow.MessageType.Error) or [])
    commands.append(
        dict(command=label, rc=status, errors=errors, output=list(window.GetContent() or []))
    )
    if status or errors:
        raise RuntimeError(f"{label} returned {status}: {errors}")


def add_event(event_kind, terminal, events):
    if event_kind == "fault":
        for name, time, fault_type in (
            ("Terminal_3ph", FAULT_ON, 0), ("Clear_terminal_fault", FAULT_OFF, 4)
        ):
            event = events.CreateObject("EvtShc", name)
            event.p_target, event.time, event.i_shc = terminal, time, fault_type
        return {"on_s": FAULT_ON, "off_s": FAULT_OFF, "duration_s": FAULT_OFF - FAULT_ON}

    # Close a small resistive load onto the original terminal with the external
    # grid still connected. This leaves the original controller and its lag in service.
    grid = terminal.GetParent()
    bus = grid.CreateObject("ElmTerm", "Small_step_load_bus")
    bus.uknom = KV
    branch = grid.CreateObject("ElmCoup", "Small_step_load_breaker")
    branch.bus1 = terminal.CreateObject("StaCubic", "Small_step_supply")
    branch.bus2 = bus.CreateObject("StaCubic", "Small_step_incomer")
    branch.on_off = 0
    load = grid.CreateObject("ElmLod", "Small_step_active_load")
    load.bus1 = bus.CreateObject("StaCubic", "Small_step_load")
    load.plini, load.qlini = 0.01 * SB, 0.0
    event = events.CreateObject("EvtSwitch", "Connect_small_active_load")
    event.p_target, event.time, event.i_switch = branch, FAULT_ON, 1
    return {"on_s": FAULT_ON, "load_mw": load.plini}


def monitored_channels(terminal, converter, controller):
    return (
        (terminal, "m:u", "voltage_pu"),
        (converter, "m:I:bus1", "current_ka"),
        (converter, "m:P:bus1", "active_mw"),
        (controller, "s:f_hz", "frequency_hz"),
        (controller, "s:trip", "trip"),
        (controller, "s:th", "angle_rad"),
        (controller, "s:pp", "filtered_active_pu"),
        (controller, "s:wf", "damping_filter_pu"),
    )


def run_study(app, pf, template, audit, output):
    case_id = audit["case"]
    inertia, tau_p, step, event_kind = CASES[case_id]
    project, composite, converter, terminal = network(app, template, f"TR4_B1_{case_id}")
    block = create_block(app)
    _, controller = wire(app, composite, block)
    commands = audit["native_commands"]
    ldf, inc, sim, events = (
        app.GetFromStudyCase(kind) for kind in ("ComLdf", "ComInc", "ComSim", "IntEvt")
    )
    audit["event"] = add_event(event_kind, terminal, events)
    run_command(app, pf, commands, "BlkDef.Check", block.Check)
    run_command(app, pf, commands, "ComLdf", ldf.Execute)
    assert app.IsLdfValid()
    voltage = terminal.GetAttribute("m:u")
    phase = math.radians(terminal.GetAttribute("m:phiu"))
    p_pu = converter.GetAttribute("m:P:bus1") / SB
    q_pu = converter.GetAttribute("m:Q:bus1") / SB
    v = voltage * complex(math.cos(phase), math.sin(phase))
    e = v + 1j * XL * (complex(p_pu, q_pu) / v).conjugate()
    requested = [1.0, p_pu, q_pu, abs(e), math.atan2(e.imag, e.real), XL, 0.04, 0.05,
                 inertia, 0.0, 100.0, 50.0, 50.0, tau_p, 0.020, 1.0, 1.5, 0.3, 2.0]
    controller.params = requested
    readback = controller.params
    assert len(readback) == len(requested)
    assert all(math.isclose(a, b, rel_tol=2e-7, abs_tol=1e-8) for a, b in zip(readback, requested))
    audit["initial"] = {
        "voltage_pu": voltage,
        "terminal_phase_rad": phase,
        "load_flow_p_pu": p_pu,
        "load_flow_q_pu": q_pu,
        "controller_parameters": dict(zip(PARAMS.split(","), readback)),
    }
    monitor = app.GetActiveStudyCase().CreateObject("ElmRes", f"RMS_{case_id}")
    inc.iopt_sim, inc.iopt_net = "rms", "sym"
    inc.dtgrd, inc.iopt_adapt, inc.tstart = step, 0, 0.0
    inc.p_event, inc.p_resvar = events, monitor
    sim.tstop = 10.0 if event_kind == "fault" else 3.0
    audit["integration"] = {
        "step_s": inc.dtgrd, "adaptive": bool(inc.iopt_adapt), "stop_s": sim.tstop,
        "mode": inc.iopt_sim, "network": inc.iopt_net,
    }
    channels = monitored_channels(terminal, converter, controller)
    for obj, variable, label in channels:
        rc = monitor.AddVariable(obj, variable)
        assert rc in (0, None), (obj.loc_name, variable, label, rc)
    audit["result_channels"] = {label: variable for _, variable, label in channels}
    run_command(app, pf, commands, "ComInc", inc.Execute)
    run_command(app, pf, commands, "ComSim", sim.Execute)
    rows = results(monitor, channels, "B1", case_id)
    assert rows and math.isclose(rows[-1]["time_s"], sim.tstop, abs_tol=step + 1e-8)
    write_csv(output / f"{case_id}.csv", rows)
    audit["rows"] = len(rows)
    audit["final_time_s"] = rows[-1]["time_s"]
    app.CommitTransaction()
    project.Deactivate()
    return project


def export_project(app, pf, project, output, audit):
    export = app.GetCurrentUser().CreateObject("ComPfdexport", "TR4_B1_export")
    target = output / "TR4_B1_H2_Tp10ms.pfd"
    export.g_file = str(target)
    export.g_objects = [project]
    dispatch = {"case": EXPORT_CASE, "file": target.name, "native_commands": []}
    audit["export"] = dispatch
    run_command(app, pf, dispatch["native_commands"], "ComPfdexport", export.Execute)
    dispatch["bytes"] = target.stat().st_size
    assert dispatch["bytes"] > 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pf_root", type=Path)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("--output", type=Path, default=HERE)
    parser.add_argument("--case", action="append", choices=CASES)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    runtime = args.runtime.resolve()
    runtime.mkdir(parents=True, exist_ok=True)
    root = args.pf_root.resolve()
    database = Path(tempfile.mkdtemp(prefix="b1_rms_", dir=runtime))
    audit = {"workspace": str(database), "pf_install": str(root), "cases": []}
    os.environ["PATH"] = str(root) + os.pathsep + os.environ["PATH"]
    sys.stdout.reconfigure(errors="backslashreplace")
    failed = False
    with os.add_dll_directory(str(root)):
        sys.path.insert(0, str(root / "Python/3.10"))
        import powerfactory as pf

        app = pf.GetApplicationExt(None, None, f'/general.workspacedirectory "{database}"')
        assert app and Path(app.GetWorkspaceDirectory()).resolve() == database
        template, = [
            obj for obj in app.GetGlobalLibrary().GetContents("*.IntTemplate", 1)
            if obj.loc_name == "Droop Controlled Converter"
        ]
        for case_id in args.case or CASES:
            entry = {"case": case_id, "kind": CASES[case_id][3], "native_commands": []}
            audit["cases"].append(entry)
            try:
                project = run_study(app, pf, template, entry, output)
                if case_id == EXPORT_CASE:
                    export_project(app, pf, project, output, audit)
                print(f"{case_id}: {entry['rows']} RMS samples through {entry['final_time_s']:.6f} s", flush=True)
            except (AssertionError, AttributeError, OSError, RuntimeError, TypeError, ValueError) as exc:
                failed = True
                entry["error"] = repr(exc)
                print(f"{case_id}: {exc!r}", flush=True)
                if app.GetActiveProject():
                    app.GetActiveProject().Deactivate()
            finally:
                write_json(output / "native_audit.json", audit)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
