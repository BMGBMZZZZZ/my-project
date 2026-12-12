"""Re-run the 14 frozen T4 fault inputs in a disposable PowerFactory 2024 library."""

import argparse
import csv
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sys
import tempfile


OUTPUTS = Path(__file__).resolve().parents[2]
CARDS = OUTPUTS / "tr4_v03_20261211/t4_module_cards"
QUEUE = OUTPUTS / "tr4_finish_20261212/fault/first_14.csv"
SOURCE = OUTPUTS / "tr4_archive/TR4-PF-v0.11-2026-12-11/inputs/T4/TR4_T4_PF2024_IEC018.pfd"
SOURCE_SHA256 = "ea67f4a2588096d494061e5941ead5b247b4709b61f8628c4fe2b70c5321f2c4"
EXPECTED = (1014, 1010, 1038, 1042, 1050, 1046, 1074, 1078, 1030, 1034, 510, 582, 942, 978)
VOLTAGE = ("m:u", "m:ur", "m:ui", "m:phiu", "m:U", "m:Ul")
SHORT_CIRCUIT_VOLTAGE = ("m:u1", "m:u1r", "m:u1i", "m:us", "m:upref", "m:urpref", "m:uipref",
                         "m:phiupref", "m:Upref", "m:Ulpref")


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def input_rows():
    if digest(SOURCE) != SOURCE_SHA256:
        raise ValueError("Frozen T4 source fingerprint changed")
    queue = read_csv(QUEUE)
    frozen = read_csv(CARDS / "t1_pf_faults.csv")
    if tuple(int(row["pf_source_line"]) for row in queue) != EXPECTED:
        raise ValueError("Unexpected 14-case queue")
    for row in queue:
        original = frozen[int(row["pf_source_line"]) - 2]
        keys = "mode section event method bess_count location fault warnings".split()
        if any(row[key] != original[key] for key in keys):
            raise ValueError(f"Archived fault key mismatch in row {row['pf_source_line']}")
        if (row["mode"], row["fault"], row["bess_count"]) != ("M21", "3PH", "4"):
            raise ValueError(f"Unexpected mode, fault or source count: {row}")
        if float(row["pcs_limit_pu"]) != float(original["pcs_limit"]):
            raise ValueError("Archived current-limit mismatch")
        if abs(float(row["pf_fault_ka"]) - float(original["fault_current_ka"])) > 1e-8:
            raise ValueError("Archived current mismatch")
    return queue


def save(path, report):
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def collect(obj, keys, read_value):
    return {key: read_value(obj, key) for key in keys}


def bus_snapshot(bus, read_value, fault=False):
    fields = [*VOLTAGE, *(f"m:{code}:{phase}" for code in ("u", "phiu") for phase in "ABC")]
    if fault:
        fields += [*SHORT_CIRCUIT_VOLTAGE, "m:Ikss", "m:phii", "m:R", "m:X", "m:Z",
                   *(f"m:{code}:{phase}" for code in ("Ikss", "phii") for phase in "ABC")]
    return dict(full_name=bus.GetFullName(), nominal_kv=bus.uknom, values=collect(bus, fields, read_value))


def branch_snapshot(branch, read_value, fault=False):
    fields = ("Ikss", "I", "ikss", "phii", "u", "phiu") if fault else ("I", "P", "Q", "phii", "u", "phiu")
    sides = {side: collect(branch, [f"m:{key}:{side}{phase}" for key in fields
                                   for phase in ("", ":A", ":B", ":C")], read_value)
             for side in ("bus1", "bus2")}
    terminals = {side: bus_snapshot(branch.GetAttribute(side).GetParent(), read_value, fault)
                 for side in ("bus1", "bus2")}
    line_type = branch.typ_id
    typ = collect(line_type, ("uline", "rline", "xline", "bline", "rline0", "xline0", "bline0",
                              "cline", "cline0", "rtemp", "tline", "tlineend"), read_value)
    return dict(full_name=branch.GetFullName(), length_km=branch.dline, type_name=line_type.GetFullName(),
                type_parameters=typ, ends=sides, terminals=terminals)


def generator_snapshot(bank, read_value, fault=False):
    fields = ("m:Ikss:bus1", "m:phii:bus1", "m:P:bus1", "m:Q:bus1", "imax", "sgn")
    if not fault:
        fields = ("m:P:bus1", "m:Q:bus1", "m:I:bus1", "m:phii:bus1", "pgini", "qgini", "imax", "sgn")
    sources = {}
    for name in ("BESS_A", "BESS_B", "BESS_C", "BESS_D", "PV_A", "PV_B", "PV_C", "PV_D"):
        obj = bank.o[name]
        bus = obj.bus1.GetParent()
        controls = ("iShcModel", "Kfactor", "K", "uDeadband", "Ikss3PF", "searchBlockTrf")
        diagnostics = ("di1ss", "di1ssmax", "du1ss", "icursslim")
        values = collect(obj, [*fields, *controls,
                               *(f"{p}:{name}{suffix}" for name in diagnostics if fault
                                 for p in ("c", "m") for suffix in ("", ":bus1")),
                               *(f"m:{prop}:bus1:{p}" for prop in ("Ikss", "I", "phii") for p in "ABC")],
                         read_value)
        is_active = not obj.outserv
        current_ka = values.get("m:Ikss:bus1")
        rated_ka = obj.sgn / (math.sqrt(3) * bus.uknom)
        sources[name] = dict(in_service=is_active, values=values, nominal_kv=bus.uknom, rated_current_ka=rated_ka,
                             fault_current_pu=(current_ka / rated_ka if is_active and current_ka is not None else None),
                             terminal=bus_snapshot(bus, read_value, fault))
    return sources


def variables(obj, names):
    definitions = {}
    for name in names:
        try:
            if obj.HasAttribute(name):
                definitions[name] = dict(unit=obj.GetAttributeUnit(name), description=obj.GetAttributeDescription(name))
        except (AttributeError, RuntimeError, ValueError):
            continue
    return definitions


def run_case(bank, pf, value, row, *, command_method=None, command_overrides=None):
    mode, section, method, location, fault = (row[key] for key in ("mode", "section", "method", "location", "fault"))
    app = bank.app
    app.ResetCalculation()
    event = bank.prepare(mode, section, method, float(row["pcs_limit_pu"]), False)
    if event != row["event"]:
        raise RuntimeError(f"Unexpected prefault event {event}")
    ldf_ok = bool(bank.solve(method))
    target = bank.target(location)
    branch = bank.feeder_lines.get(location)
    temperature_field = bank.ctx.iface.v("build.fields.TypLne.end_temperature")
    snapshot = dict(ldf_valid=ldf_ok, ldf_log=dict(bank.state.last),
                    target=bus_snapshot(target, value),
                    buses={tag: bus_snapshot(bank.target(tag), value)
                           for tag in ("NEW35", "LOAD35", "LOAD10_I", "LOAD10_II")},
                    transformers={tag: collect(bank.o[tag], ("nntap", "c:loading"), value)
                                  for tag in ("TR_MAIN_I", "TR_MAIN_II")},
                    shunt_steps={tag: value(bank.o[tag], "ncapa") for tag in ("CAP_LOAD_I", "CAP_LOAD_II")},
                    motors={tag: dict(
                        motor_in_service=not bank.o[f"MOTOR_{tag}"].outserv,
                        static_in_service=not bank.motor_loads[tag].outserv,
                        static_power=collect(bank.motor_loads[tag], ("plini", "qlini"), value))
                            for tag in ("I", "II")},
                    sources=generator_snapshot(bank, value),
                    feeder_end_temperature={name: value(line.typ_id, temperature_field)
                                            for name, line in bank.feeder_lines.items()})
    if branch is not None:
        snapshot["feeder"] = branch_snapshot(branch, value)
    cmd = bank.shc
    bank.configure(command_method or method, location, fault)
    for name, expected in (command_overrides or {}).items():
        cmd.SetAttribute(name, expected)
        if cmd.GetAttribute(name) != expected:
            raise RuntimeError(f"Short-circuit {name} failed readback")
    command_fields = ["Rf", "Xf", "iopt_mde", "iopt_allbus", "iopt_shc", "iopt_prot", "ildfinit",
                      "iiterMethod", "cfac_full", "iopt_cur", "iopt_brc", "iec_pub", "iopt_peak"]
    command_parameters = {}
    for name in command_fields:
        if cmd.HasAttribute(name):
            command_parameters[name] = cmd.GetAttribute(name)
    log = dict(source_line=int(row["pf_source_line"]), input=row, prefault=snapshot,
               command=command_parameters, command_definitions=variables(cmd, command_fields),
               command_target=cmd.shcobj.GetFullName())
    if log["command_target"] != target.GetFullName():
        raise RuntimeError("Short-circuit command target failed readback")
    if not ldf_ok:
        return log
    out = app.GetOutputWindow()
    out.Clear()
    log["rc"] = cmd.Execute()
    log["valid"] = bool(app.IsShcValid())
    log["warnings"] = list(out.GetContent(pf.OutputWindow.MessageType.Warn) or [])
    log["errors"] = list(out.GetContent(pf.OutputWindow.MessageType.Error) or [])
    log["native_output"] = list(out.GetContent() or [])
    if log["rc"] == 0 and log["valid"] and not log["errors"]:
        log["fault_current_ka"] = value(target, "m:Ikss")
        if log["fault_current_ka"] is not None:
            log["difference_from_archive_ka"] = log["fault_current_ka"] - float(row["pf_fault_ka"])
        log["target_fault"] = bus_snapshot(target, value, fault=True)
        log["bus_definitions"] = variables(target, log["target_fault"]["values"])
        log["fault_measurements"] = bank.relay_measurements(fault)
        log["fault_sources"] = generator_snapshot(bank, value, fault=True)
        if branch is not None:
            log["fault_feeder"] = branch_snapshot(branch, value, fault=True)
    return log


def execute(queue, output):
    sys.path.insert(0, str(CARDS))
    from scan import FaultBank, PF, engine, value

    db = output / "db"
    db.mkdir()
    os.environ["PATH"] = str(PF) + os.pathsep + os.environ["PATH"]
    os.environ["POWERFACTORY_HOME"] = str(PF)
    print(f"Connecting to PF in {db}", flush=True)
    with os.add_dll_directory(str(PF)):
        app, pf = engine(db)
        if str(pf.__version__) != "24.0.2":
            raise RuntimeError(f"Unexpected PF version {pf.__version__}")
        if app.GetActiveProject() or app.GetCurrentUser().GetContents("*.IntPrj", 1):
            raise RuntimeError("PF library is not empty")
        save(output / "connection.json", dict(workspace=str(db), pf_version=str(pf.__version__)))
        bank = FaultBank(app)
        records = []
        repeats = [next(row for row in queue if row["pf_source_line"] == str(index)) for index in (1038, 1014)]
        for i, row in enumerate([*queue, *repeats], 1):
            print(f"Case {i}/16, archive row {row['pf_source_line']}", flush=True)
            report = run_case(bank, pf, value, row)
            name = f"{i:02d}_{row['pf_source_line']}.json"
            save(output / name, report)
            summary = {key: report.get(key) for key in
                       ("source_line", "rc", "valid", "fault_current_ka", "difference_from_archive_ka")}
            records.append(dict(**summary, evidence=name, repeat=i > 14,
                                warnings=len(report.get("warnings", [])), errors=len(report.get("errors", []))))
        app.ResetCalculation()
        bank.project.Deactivate()
    if digest(SOURCE) != SOURCE_SHA256:
        raise RuntimeError("Frozen T4 source fingerprint changed")
    save(output / "summary.json", dict(primary_count=14, repeat_count=2, source_sha256=SOURCE_SHA256, cases=records))
    print(output, flush=True)
    return all(record["valid"] and record["rc"] == 0 and not record["errors"] and
               record["fault_current_ka"] is not None for record in records)


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--out", type=Path, help="New results directory. Defaults to a fresh directory in TEMP.")
    args.add_argument("--check", action="store_true", help="Validate inputs without importing PowerFactory.")
    options = args.parse_args()
    queue = input_rows()
    if options.check:
        print(f"Validated {len(queue)} input rows and frozen PFD {SOURCE_SHA256}")
        return 0
    output = options.out.resolve() if options.out else Path(tempfile.mkdtemp(prefix="tr4_s6_")).resolve()
    if options.out:
        output.mkdir(parents=True, exist_ok=False)
    return 0 if execute(queue, output) else 1


if __name__ == "__main__":
    sys.exit(main())
