"""Supplement the corrected B1 and shared A1/B1 native RMS acceptance record."""

import argparse
import math
import os
from pathlib import Path
from statistics import mean
import sys
import tempfile

HERE = Path(__file__).resolve().parent
SYNC = HERE.parent / "route-v0.11-b1-sync"
sys.path.insert(0, str(SYNC))
from run_b1_rms import (
    FAULT_OFF, FAULT_ON, KV, PARAMS, SB, XL, add_event, create_block,
    monitored_channels, network, results, run_command, wire, write_csv, write_json,
)
from study_io import read_csv


I_BASE = SB / (math.sqrt(3) * KV)
CASES = {
    "b1_no_event": ("B1", "no_event", 1.5, 10.0),
    "b1_sustained_limit": ("B1", "sustained_limit", 1.5, 4.0),
    "b1_fault_k11": ("B1", "fault", 1.1, 10.0),
    "b1_low_voltage_timer": ("B1", "persistent_fault", 1.5, 3.2),
    "a1_droop": ("A1", "island_droop", 1.5, 4.0),
    "b1_droop": ("B1", "island_droop", 1.5, 4.0),
}


def switched_bus(terminal, name):
    grid = terminal.GetParent()
    downstream = grid.CreateObject("ElmTerm", f"Bus_{name}")
    downstream.uknom = KV
    switch = grid.CreateObject("ElmCoup", f"Switch_{name}")
    switch.bus1 = terminal.CreateObject("StaCubic", f"Upstream_{name}")
    switch.bus2 = downstream.CreateObject("StaCubic", f"Downstream_{name}")
    switch.on_off = 0
    return grid, downstream, switch


def create_switch_event(events, switch, name, time, on):
    event = events.CreateObject("EvtSwitch", name)
    event.p_target, event.time, event.i_switch = switch, time, on


def sustained_limit(terminal, events):
    grid, bus, switch = switched_bus(terminal, "Inductive_load")
    reactor = grid.CreateObject("ElmShnt", "Inductive_load")
    reactor.bus1 = bus.CreateObject("StaCubic", "Inductive_load")
    reactor.ushnm, reactor.shtype = KV, 1
    expected_x = KV ** 2 / (32 * SB)
    for key, value in (("xrea", expected_x), ("qrean", 32 * SB), ("qtotn", 32 * SB), ("qtotn", -32 * SB)):
        if reactor.HasAttribute(key):
            try:
                reactor.SetAttribute(key, value)
            except (TypeError, AttributeError):
                continue
            if abs(reactor.GetAttribute("xrea") / expected_x - 1) < 1e-4:
                break
    else:
        raise RuntimeError(f"Unexpected reactor reactance {reactor.GetAttribute('xrea')}")
    if reactor.HasAttribute("qfrea"):
        reactor.SetAttribute("qfrea", 0.0)
    create_switch_event(events, switch, "Connect_inductive_load", 0.5, 1)
    create_switch_event(events, switch, "Remove_inductive_load", 3.1, 0)
    return {"on_s": 0.5, "off_s": 3.1, "reactance_ohm": reactor.GetAttribute("xrea")}


def island_droop(terminal, converter, events):
    grid, bus, switch = switched_bus(terminal, "Droop_step")
    external, = grid.GetContents("External_grid.ElmXnet", 0)
    external.outserv = 1
    converter.ip_ctrl, converter.av_mode, converter.usetp = 1, "constv", 1.0
    for location, name, mw in ((terminal, "Base_load", 0.10 * SB), (bus, "Droop_step", 0.02 * SB)):
        load = grid.CreateObject("ElmLod", name)
        load.bus1 = location.CreateObject("StaCubic", name)
        load.plini, load.qlini = mw, 0.0
    create_switch_event(events, switch, "Connect_active_load", 0.5, 1)
    return {"on_s": 0.5, "added_load_mw": 0.02 * SB}


def setup_event(kind, terminal, converter, events):
    if kind == "fault":
        return add_event(kind, terminal, events)
    if kind == "persistent_fault":
        event = events.CreateObject("EvtShc", "Persistent_terminal_3ph")
        event.p_target, event.time, event.i_shc = terminal, FAULT_ON, 0
        return {"on_s": FAULT_ON}
    if kind == "sustained_limit":
        return sustained_limit(terminal, events)
    if kind == "island_droop":
        return island_droop(terminal, converter, events)
    return {}


def numeric_rows(rows):
    return [
        {key: float(value) for key, value in row.items() if key not in ("mode", "scenario")}
        for row in rows
    ]


def window(rows, t_start, t_end):
    return [row for row in rows if t_start <= row["time_s"] <= t_end]


def channel_range(rows, channel):
    values = [row[channel] for row in rows]
    return [min(values), max(values)]


def settling_time(rows, predicate):
    samples = [row for row in rows if row["time_s"] >= FAULT_OFF]
    last_outside = max((i for i, row in enumerate(samples) if not predicate(row)), default=-1)
    if last_outside + 1 >= len(samples):
        return None
    first = samples[last_outside + 1]["time_s"]
    return first - FAULT_OFF if samples[-1]["time_s"] - first >= 0.5 else None


def frequency_recovery(rows):
    return settling_time(rows, lambda row: abs(row["frequency_hz"] - 50.0) <= 0.5)


def evaluate(rows, kind, imax, p):
    trip_peak = max(row["trip"] for row in rows)
    if kind == "persistent_fault":
        trip = next(row for row in rows if row["trip"] > 0.5)
        low_since = next(row["time_s"] for row in rows if row["voltage_pu"] < p["Utrip"])
        delay = trip["time_s"] - low_since
        assert all(row["voltage_pu"] < p["Utrip"] for row in window(rows, low_since, trip["time_s"]))
        assert abs(delay - p["Ttrip"]) < 0.010
        tail = window(rows, trip["time_s"] + 0.05, rows[-1]["time_s"])
        assert max(row["current_ka"] for row in tail) < 0.01 * I_BASE
        return {"trip_signal_max": trip_peak, "low_since_s": low_since,
                "trip_time_s": trip["time_s"], "trip_delay_s": delay,
                "post_trip_maximum_current_ka": max(row["current_ka"] for row in tail)}

    assert trip_peak == 0
    detail = {"trip_signal_max": trip_peak}
    if kind == "no_event":
        limits = {"voltage_pu": 1e-5, "current_ka": 1e-5, "active_mw": 1e-3, "frequency_hz": 1e-4}
        spans = {}
        for key, limit in limits.items():
            low, high = channel_range(rows, key)
            spans[key] = high - low
            assert spans[key] < limit, (key, spans[key])
        detail["10s_channel_peak_to_peak"] = spans
    elif kind == "sustained_limit":
        hold = window(rows, 0.55, 3.05)
        u_min, u_max = channel_range(hold, "voltage_pu")
        i_min, i_max = channel_range(hold, "current_ka")
        assert u_min > p["Utrip"] and u_max < 0.85
        assert 0.995 * imax * I_BASE <= i_min <= i_max <= 1.005 * imax * I_BASE
        assert hold[-1]["time_s"] - hold[0]["time_s"] > 2.0
        detail.update(hold_s=hold[-1]["time_s"] - hold[0]["time_s"],
                      voltage_pu=[u_min, u_max], current_ka=[i_min, i_max])
    elif kind == "fault":
        fault = window(rows, FAULT_ON + 0.01, FAULT_OFF - 0.01)
        u_max = max(row["voltage_pu"] for row in fault)
        i_min, i_max = channel_range(fault, "current_ka")
        assert u_max < 1e-4 and 0.995 * imax * I_BASE <= i_min <= i_max <= 1.005 * imax * I_BASE
        pre = mean(row["active_mw"] for row in window(rows, 0.10, 0.45))
        detail.update(maximum_fault_voltage_pu=u_max, fault_current_ka=[i_min, i_max],
                      frequency_only_recovery_after_clear_s=frequency_recovery(rows),
                      frequency_and_active_recovery_after_clear_s=settling_time(
                          rows, lambda row: abs(row["frequency_hz"] - 50.0) <= 0.5
                          and abs(row["active_mw"] - pre) <= 0.02 * SB))
    elif kind == "island_droop":
        pre = mean(row["active_mw"] for row in window(rows, 0.10, 0.45))
        steady = window(rows, 3.5, rows[-1]["time_s"])
        power = mean(row["active_mw"] for row in steady)
        frequency = mean(row["frequency_hz"] for row in steady)
        delta_p = (power - pre) / SB
        expected = p["fn"] * (1 - p["mp"] * delta_p)
        p_span = channel_range(steady, "active_mw")
        f_span = channel_range(steady, "frequency_hz")
        assert abs(delta_p - 0.02) < 0.001
        assert f_span[1] - f_span[0] < 0.001 and p_span[1] - p_span[0] < 0.02
        assert abs(frequency - expected) < 0.0005
        detail.update(active_step_pu=delta_p, final_average_frequency_hz=frequency,
                      droop_expected_frequency_hz=expected, delta_hz=frequency - expected)
    return detail


def run_case(app, pf, template, name, audit, output):
    mode, kind, imax, tstop = CASES[name]
    audit.update(mode=mode, event_kind=kind, limit_pu=imax)
    project, composite, converter, terminal = network(app, template, "TR4_acceptance_" + name)
    block = create_block(app)
    _, controller = wire(app, composite, block)
    ldf, inc, sim, events = (app.GetFromStudyCase(k) for k in ("ComLdf", "ComInc", "ComSim", "IntEvt"))
    audit["event"] = setup_event(kind, terminal, converter, events)
    commands = audit["native_commands"]
    run_command(app, pf, commands, "BlkDef.Check", block.Check)
    run_command(app, pf, commands, "ComLdf", ldf.Execute)
    assert app.IsLdfValid()
    voltage = terminal.GetAttribute("m:u")
    angle = math.radians(terminal.GetAttribute("m:phiu"))
    p_pu = converter.GetAttribute("m:P:bus1") / SB
    q_pu = converter.GetAttribute("m:Q:bus1") / SB
    v = voltage * complex(math.cos(angle), math.sin(angle))
    e = v + 1j * XL * (complex(p_pu, q_pu) / v).conjugate()
    tau_p = 0.010 if mode == "B1" else 0.020
    requested = [float(mode == "B1"), p_pu, q_pu, abs(e), math.atan2(e.imag, e.real), XL, 0.04, 0.05,
                 2.0, 0.0, 100.0, 50.0, 50.0, tau_p, 0.020, 1.0, imax, 0.3, 2.0]
    controller.params = requested
    params = controller.params
    assert len(params) == len(requested)
    assert all(math.isclose(a, b, rel_tol=2e-7, abs_tol=1e-8) for a, b in zip(params, requested))
    audit["parameters"] = dict(zip(PARAMS.split(","), params))
    monitor = app.GetActiveStudyCase().CreateObject("ElmRes", "Acceptance_" + name)
    inc.iopt_sim, inc.iopt_net = "rms", "sym"
    inc.dtgrd, inc.iopt_adapt, inc.tstart = 0.001, 0, 0.0
    inc.p_event, inc.p_resvar, sim.tstop = events, monitor, tstop
    channels = monitored_channels(terminal, converter, controller)
    for subject, signal, label in channels:
        assert monitor.AddVariable(subject, signal) in (0, None), label
    run_command(app, pf, commands, "ComInc", inc.Execute)
    run_command(app, pf, commands, "ComSim", sim.Execute)
    rows = results(monitor, channels, mode, name)
    assert rows and abs(rows[-1]["time_s"] - tstop) < 0.0011
    write_csv(output / f"{name}.csv", rows)
    audit["rows"] = len(rows)
    audit["metrics"] = evaluate(numeric_rows(rows), kind, imax, audit["parameters"])
    app.CommitTransaction()
    project.Deactivate()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pf_root", type=Path)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("--output", type=Path, default=HERE)
    parser.add_argument("--case", action="append", choices=CASES)
    args = parser.parse_args()
    root, runtime, output = args.pf_root.resolve(), args.runtime.resolve(), args.output.resolve()
    runtime.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    database = Path(tempfile.mkdtemp(prefix="d3_acceptance_", dir=runtime))
    os.environ["PATH"] = str(root) + os.pathsep + os.environ["PATH"]
    sys.stdout.reconfigure(errors="backslashreplace")
    audit = {
        "workspace": str(database), "rms_step_s": 0.001, "cases": [],
        "prior_fault_frequency_only_recovery_after_clear_s": {
            name: frequency_recovery(numeric_rows(read_csv(SYNC / f"{name}.csv")))
            for name in ("fault_h2_20ms", "fault_h05_20ms", "fault_h2_10ms", "fault_h2_10ms_dt05")
        },
    }
    failed = False
    with os.add_dll_directory(str(root)):
        sys.path.insert(0, str(root / "Python/3.10"))
        import powerfactory as pf

        app = pf.GetApplicationExt(None, None, f'/general.workspacedirectory "{database}"')
        assert app and Path(app.GetWorkspaceDirectory()).resolve() == database
        template, = [obj for obj in app.GetGlobalLibrary().GetContents("*.IntTemplate", 1)
                     if obj.loc_name == "Droop Controlled Converter"]
        for name in args.case or CASES:
            evidence = {"case": name, "native_commands": []}
            audit["cases"].append(evidence)
            try:
                run_case(app, pf, template, name, evidence, output)
                print(f"{name}: {evidence['rows']} rows; {evidence['metrics']}", flush=True)
            except (AssertionError, AttributeError, RuntimeError, StopIteration, TypeError, ValueError) as exc:
                failed = True
                evidence["error"] = repr(exc)
                print(f"{name}: {exc!r}", flush=True)
                if app.GetActiveProject():
                    app.GetActiveProject().Deactivate()
            finally:
                write_json(output / "regfm_acceptance.json", audit)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
