"""Run the S7 parameter matrix by reusing each identical native topology."""

import argparse
from itertools import product
import json
import math
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from drive import (
    EVENTS, STATES, configure, engine, event_case, motor_inputs, save_wave, template, write_json,
)


def adjust_loads(motors, code, share, tag, exponent):
    feeder = math.sqrt(3) * 10.5 * 245.7 / 1000 * code.POWER_FACTOR
    power_kw = 2500.0 if share == "base" else float(share) * feeder * code.EFFICIENCY * 1000
    p = feeder - power_kw / 1000 / code.EFFICIENCY
    assert p > 0
    for motor, typ, load in motors.values():
        typ.pgn, typ.tag = power_kw, tag
        motor.pgini, motor.mdmex = power_kw / 1000, exponent
        load.plini, load.qlini = p, p * math.tan(math.acos(code.POWER_FACTOR))
        assert math.isclose(typ.pgn, power_kw, rel_tol=1e-7)
    return {"motor_kw": power_kw, "static_mw_per_feeder": p,
            "torsional_inertia_kg_m2": {i: setup[1].J for i, setup in motors.items()}}


def case_key(state, share, tag, exponent, mode, name):
    return f"{state}_{share.replace('.', 'p')}_J{tag:g}_N{exponent:g}_{mode}_{name}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("pf_root", type=Path)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--state", action="append", choices=STATES)
    parser.add_argument("--mode", action="append", choices=("A1", "B1"))
    parser.add_argument("--event", action="append", choices=EVENTS)
    parser.add_argument("--share", action="append", choices=("base", "0.3", "0.9"))
    parser.add_argument("--step", type=float, default=0.005)
    parser.add_argument("--stop", type=float, default=8.0)
    parser.add_argument("--resume", type=Path, action="append", default=[])
    parser.add_argument("--mitigation", choices=("static", "staged"))
    parser.add_argument("--cases-from", type=Path, help="select failed or interrupted cases from a prior native audit")
    parser.add_argument("--interrupted-only", action="store_true")
    parser.add_argument("--listed", action="store_true", help="select every case listed in --cases-from")
    parser.add_argument("--regularize", action="store_true")
    args = parser.parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")
    output = args.output.resolve()
    traces = output / "traces"
    traces.mkdir(parents=True, exist_ok=True)
    chosen = None
    if args.cases_from:
        prior = json.loads(args.cases_from.read_text(encoding="utf-8"))
        chosen = {r["case"] for r in prior["cases"] if args.listed or "error" in r
                  or (not args.interrupted_only and "metrics" in r and not r["metrics"]["passes_study_gate"])}
    prior_keys = set()
    for source in args.resume:
        loaded = json.loads(source.read_text(encoding="utf-8"))
        prior_keys.update(r["case"] for r in loaded["cases"] if "metrics" in r or r.get("not_energized"))
    audit = {"step_s": args.step, "stop_s": args.stop, "mitigation": args.mitigation, "setups": [],
             "cases": [], "regularized_circle": args.regularize}
    with engine(args.pf_root.resolve(), args.runtime.resolve(), "s7_matrix_") as (app, pf, db):
        audit["workspace"] = str(db)
        builder, motor_code, motor_type = motor_inputs(args.workspace.resolve())
        stock = template(app)
        variants = tuple(product(args.share or ("base", "0.3", "0.9"), (1.0, 3.0), (0.0, 2.0)))
        for state, mode in product(args.state or STATES, args.mode or ("A1", "B1")):
            events = [(v, name, case_key(state, *v, mode, name)) for v, name in product(variants, args.event or EVENTS)]
            selected = [(v, name, key) for v, name, key in events if (chosen is None or key in chosen) and key not in prior_keys]
            if not selected:
                continue
            log = {"state": state, "mode": mode, "native_commands": []}
            audit["setups"].append(log)
            try:
                setup = configure(app, pf, stock, builder, motor_code, motor_type, state,
                                  "base", 1.0, 0.0, mode, log["native_commands"], args.mitigation, args.regularize)
            except (AssertionError, AttributeError, KeyError, RuntimeError, TypeError, ValueError) as exc:
                log["error"] = repr(exc)
                print(state, mode, "setup", repr(exc), flush=True)
                if app.GetActiveProject():
                    app.GetActiveProject().Deactivate()
                continue
            last_variant = None
            for v, name, key in selected:
                report = {"case": key, "design": [state, *v, mode], "fault_case": name, "native_commands": []}
                audit["cases"].append(report)
                if state == "Iopen_ES2" and name.startswith("LF2"):
                    report["not_energized"] = True
                else:
                    try:
                        if v != last_variant:
                            definition = adjust_loads(setup[3], motor_code, *v)
                            last_variant = v
                        report["load_configuration"] = definition
                        wave = event_case(app, pf, name, setup, mode, report, args.step, args.stop, args.mitigation)
                        save_wave(traces / f"{key}.csv.gz", wave)
                        print(key, report["metrics"]["passes_study_gate"], flush=True)
                    except (AssertionError, AttributeError, KeyError, RuntimeError, StopIteration, TypeError, ValueError) as exc:
                        report["error"] = repr(exc)
                        print(key, repr(exc), flush=True)
                write_json(output / "native.json", audit)
            setup[0].Deactivate()
    write_json(output / "native.json", audit)
    if any("error" in d for d in audit["setups"] + audit["cases"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
