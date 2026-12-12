"""PowerFactory helpers for the follow-on TR4 RMS studies in independent libraries."""

from contextlib import contextmanager
import importlib.util
import json
import math
import os
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
WEEK1 = HERE.parents[1] / "2026-12-10" / "route-v0.11"
SYNC = HERE.parent / "route-v0.11-b1-sync"
sys.path.insert(0, str(SYNC))
from run_b1_rms import PARAMS, create_block, wire, write_csv
from study_io import read_csv


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@contextmanager
def engine(pf_root, runtime, prefix):
    os.environ["POWERFACTORY_HOME"] = str(pf_root)
    os.environ["PATH"] = str(pf_root) + os.pathsep + os.environ["PATH"]
    runtime.mkdir(parents=True, exist_ok=True)
    db = Path(tempfile.mkdtemp(prefix=prefix, dir=runtime)).resolve()
    with os.add_dll_directory(str(pf_root)):
        sys.path.insert(0, str(pf_root / "Python/3.10"))
        import powerfactory as pf

        app = pf.GetApplicationExt(None, None, f'/general.workspacedirectory "{db}"')
        assert app and Path(app.GetWorkspaceDirectory()).resolve() == db
        yield app, pf, db


def write_json(path, data):
    pending = path.with_suffix(path.suffix + ".tmp")
    pending.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                       encoding="utf-8")
    pending.replace(path)


def log_sample(lines, limit=30):
    if len(lines) <= limit:
        return lines
    head = limit // 2
    return [*lines[:head], f"[{len(lines) - limit} native output lines omitted]", *lines[-head:]]


def execute(app, pf, label, call, log):
    window = app.GetOutputWindow()
    window.Clear()
    code = call()
    errors = list(window.GetContent(pf.OutputWindow.MessageType.Error) or [])
    warnings = list(window.GetContent(pf.OutputWindow.MessageType.Warn) or [])
    output = list(window.GetContent() or [])
    retained = [line for line in output if "Evt" in line or "故障" in line or ".ElmCoup:" in line]
    log.append({"command": label, "rc": code, "errors": log_sample(errors),
                "warnings": log_sample(warnings), "warning_count": len(warnings),
                "output": log_sample(output), "output_line_count": len(output),
                "switching_event_messages": log_sample(retained)})
    if code or errors:
        raise RuntimeError(f"{label} returned {code}: {log_sample(errors, 8)}")


def template(app):
    selected, = [item for item in app.GetGlobalLibrary().GetContents("*.IntTemplate", 1)
                 if item.loc_name == "Droop Controlled Converter"]
    return selected


def regularize_circle(block):
    """Keep the numerical derivative finite at the steady-state current-circle edge."""
    expression = "iq_cap = sqrt(max(0,sqr(ImaxSS)-sqr(id_ss)))"
    lines = list(block.sAddEquat)
    assert lines.count(expression) == 1
    block.sAddEquat = [line.replace(expression, "iq_cap = sqrt(max(1e-12,sqr(ImaxSS)-sqr(id_ss)))")
                       for line in lines]


def turn_on_gfm(app, grid, stock, block, original, label):
    # Keep stock voltage/current measuring cubicles attached to the voltage source.
    # The closed link represents the original terminal without adding impedance.
    kinds = ("ElmComp", "ElmGenstat", "ElmTerm")
    before = {kind: grid.GetContents(f"*.{kind}", 0) for kind in kinds}
    fresh = [item for item in stock.GetContents("*", 0) if item.GetClassName() in kinds]
    assert grid.PasteCopy(fresh) in (0, None)
    composite, converter, port = (
        next(item for item in grid.GetContents(f"*.{kind}", 0) if item not in before[kind])
        for kind in kinds
    )
    composite.loc_name = f"GFM_frame_{label}"
    converter.loc_name = f"GFM_{label}"
    port.loc_name = f"GFM_port_{label}"
    old_bus = original.bus1.GetParent()
    port.uknom = old_bus.uknom
    join = grid.CreateObject("ElmCoup", f"GFM_link_{label}")
    join.bus1 = old_bus.CreateObject("StaCubic", f"GFM_link_{label}")
    join.bus2 = port.CreateObject("StaCubic", "Link")
    join.on_off = 1
    converter.sgn = original.sgn
    converter.pgini, converter.qgini = original.pgini, original.qgini
    converter.ip_ctrl, converter.av_mode = original.ip_ctrl, original.av_mode
    converter.usetp = original.usetp
    converter.iSimModel = 2
    original.outserv = 1
    frame, controller = wire(app, composite, block)
    frame.loc_name = f'GFM_model_{label}'
    return converter, port, controller, join


def parameter_set(device, mode, inertia=2.0, tau_p=None, limit=1.5):
    converter, port, control, _ = device
    rating = converter.sgn
    u = port.GetAttribute("m:u")
    v = u * complex(math.cos(math.radians(port.GetAttribute("m:phiu"))),
                    math.sin(math.radians(port.GetAttribute("m:phiu"))))
    p = converter.GetAttribute("m:P:bus1") / rating
    q = converter.GetAttribute("m:Q:bus1") / rating
    xl = 0.10
    emf = v + 1j * xl * (complex(p, q) / v).conjugate()
    assert math.hypot(p, q) < 1.001, (converter.loc_name, "initial S/sN", math.hypot(p, q))
    if tau_p is None:
        tau_p = 0.010 if mode == "B1" else 0.020
    requested = [float(mode == "B1"), p, q, abs(emf), math.atan2(emf.imag, emf.real), xl, 0.04, 0.05,
                 inertia, 0.0, 100.0, 50.0, 50.0, tau_p, 0.02, 1.0, limit, 0.3, 2.0]
    return requested


def initialize_group(devices, mode):
    # PowerFactory invalidates the load-flow results upon the first DSL write.
    # Snapshot each port's electrical initial conditions before setting any instance.
    requested = {name: parameter_set(device, mode) for name, device in devices.items()}
    configured = {}
    for name, values in requested.items():
        control = devices[name][2]
        control.params = values
        actual = control.params
        assert len(actual) == len(values)
        assert all(math.isclose(x, y, abs_tol=1e-8, rel_tol=2e-7) for x, y in zip(values, actual))
        configured[name] = dict(zip(PARAMS.split(","), actual))
    return configured


def switch(events, name, target, time, closed):
    obj = events.CreateObject("EvtSwitch", name)
    obj.time, obj.i_switch, obj.p_target = time, int(closed), target
    return obj


def fault(events, name, target, time, code):
    obj = events.CreateObject("EvtShc", name)
    obj.p_target, obj.time, obj.i_shc = target, time, code
    return obj


def reset_events(events):
    for obj in events.GetContents("*", 0):
        assert obj.Delete() in (0, None)


def monitor(app, inc, name, channels):
    sheet = app.GetActiveStudyCase().CreateObject("ElmRes", name)
    inc.p_resvar = sheet
    for obj, variable, label in channels:
        code = sheet.AddVariable(obj, variable)
        assert code in (0, None), (label, variable, code)
    return sheet


def read_wave(sheet, channels, vector=None):
    sheet.Load()
    indices = [-1] + [sheet.FindColumn(obj, var) for obj, var, _ in channels]
    assert min(indices[1:]) >= 0, [channels[i][2] for i, col in enumerate(indices[1:]) if col < 0]
    n = sheet.GetNumberOfRows()
    assert n > 1
    columns = None
    if vector is not None and hasattr(sheet, "GetColumnValues"):
        try:
            columns = []
            for column in indices:
                code = sheet.GetColumnValues(vector, column)
                values = vector.GetAttribute("V")
                if code or len(values) != n or not all(math.isfinite(x) for x in values):
                    columns = None
                    break
                columns.append(list(values))
        except (AttributeError, TypeError, RuntimeError):
            columns = None
    if columns is None:
        columns = [[] for _ in indices]
        for i in range(n):
            for column, values in zip(indices, columns):
                code, value = sheet.GetValue(i, column)
                assert code == 0 and math.isfinite(value), (i, column, code, value)
                values.append(value)
    sheet.Release()
    keys = ["time_s", *[name for _, _, name in channels]]
    return [dict(zip(keys, values)) for values in zip(*columns)]


def run_rms(app, pf, name, events, channels, stop, log, step=0.005, net="sym"):
    inc, sim = (app.GetFromStudyCase(key) for key in ("ComInc", "ComSim"))
    inc.iopt_sim, inc.iopt_net = "rms", net
    inc.dtgrd, inc.iopt_adapt, inc.tstart = step, 0, 0.0
    inc.p_event, sim.tstop = events, stop
    sheet = monitor(app, inc, f"RMS_{name}", channels)
    case = app.GetActiveStudyCase()
    vector = case.CreateObject("IntVec", f"Vector_{name}")
    try:
        execute(app, pf, "ComInc", inc.Execute, log)
        execute(app, pf, "ComSim", sim.Execute, log)
        wave = read_wave(sheet, channels, vector)
    finally:
        if vector is not None:
            vector.Delete()
        sheet.Delete()
    if abs(wave[-1]["time_s"] - stop) > step + 1e-8:
        raise RuntimeError(f"Only {wave[-1]['time_s']} s reached of {stop} s")
    return wave


def settling(rows, after_s, predicate, hold_s=0.5):
    subset = [r for r in rows if r["time_s"] >= after_s]
    last_outside = max((i for i, r in enumerate(subset) if not predicate(r)), default=-1)
    if last_outside + 1 >= len(subset):
        return None
    first = subset[last_outside + 1]["time_s"]
    return first - after_s if subset[-1]["time_s"] - first >= hold_s else None


def longest_duration(rows, predicate):
    start = None
    duration = 0.0
    for row in rows:
        if predicate(row):
            if start is None:
                start = row["time_s"]
            duration = max(duration, row["time_s"] - start)
        else:
            start = None
    return duration
