"""Recalculate the S042 source-injection comparisons from archived and new measurements."""

import argparse
import cmath
import csv
from hashlib import sha256
import json
import math
from pathlib import Path
import sys

import numpy as np


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUTPUTS = ROOT / "outputs"
PHASE_DOMAIN = OUTPUTS / "tr4_full_closure_20261211/step6"
NATIVE = OUTPUTS / "tr4_native_rerun_20261212/s6"
CASES = ((1014, 1.5), (1050, 1.1))

sys.path.insert(0, str(PHASE_DOMAIN))
import phase_domain as phase


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def relative(path):
    return path.relative_to(ROOT).as_posix()


def voltage(bus):
    v = bus["values"]
    return complex(v["m:ur"], v["m:ui"]) * bus["nominal_kv"] / math.sqrt(3)


def feeder_row(path, result, repeat):
    line = result["fault_feeder"]
    typ = line["type_parameters"]
    length = line["length_km"]
    if typ["rtemp"] != 20:
        raise ValueError("The feeder comparison requires the 20 C reference resistance")
    z = complex(typ["rline"], typ["xline"]) * length
    half_shunt = 1j * typ["bline"] * length * 1e-6 / 2

    def series_impedance(side, other):
        term = voltage(line["terminals"][side])
        far = voltage(line["terminals"][other])
        branch = line["ends"][side]
        current = cmath.rect(branch[f"m:Ikss:{side}"], math.radians(branch[f"m:phii:{side}"]))
        return (term - far) / (current - half_shunt * term)

    head = series_impedance("bus1", "bus2")
    tail = series_impedance("bus2", "bus1")
    return dict(source_line=result["source_line"], repeat=repeat, section=result["input"]["section"],
                location=result["input"]["location"], limit_pu=result["input"]["pcs_limit_pu"],
                nominal_r_ohm=z.real, nominal_x_ohm=z.imag, head_r_ohm=head.real, head_x_ohm=head.imag,
                tail_r_ohm=tail.real, tail_x_ohm=tail.imag, max_error_ohm=max(abs(z-head), abs(z-tail)),
                head_voltage_pu=line["terminals"]["bus1"]["values"]["m:u"],
                tail_voltage_pu=line["terminals"]["bus2"]["values"]["m:u"],
                evidence=relative(path))


def build_circuit():
    source_files = {name: phase.HAND / "build" / f"{name}.csv" for name in
                    ("load", "motor", "line", "transformer", "static_generator", "earthing_transformer", "shunt")}
    tables = {name: phase.k.rows(path) for name, path in source_files.items()}
    section_file = phase.HAND / "sections.csv"
    section, = (r for r in phase.k.rows(section_file) if r["section_id"] == "S042")

    def anchors(file, label, value):
        return {row[label]: float(row[value]) for row in phase.k.rows(phase.EXPORTS / file)
                if row["section_id"] == "S042" and row["mode_id"] == "T4-M21"
                and row["event_id"] == "NONE" and row[value] != "NA"}

    bus_file, controls_file = "pkg2_bus.csv", "pkg2_controls.csv"
    vm = anchors(bus_file, "bus_id", "vm_pu")
    ctl = anchors(controls_file, "element_id", "value")
    base = phase.k.Circuit(tables, section, vm, ctl)
    sample, = (row for row in tables["line"] if row["line_id"] == "LINE_STATION_I")
    net, _ = phase.feeder_network(base, tables, section, sample)
    paths = [*source_files.values(), section_file, phase.EXPORTS / bus_file, phase.EXPORTS / controls_file,
             PHASE_DOMAIN / "phase_domain.py", OUTPUTS / "tr4_v03_20261211/t4_module_cards/k4_island.py",
             Path(phase.k.__file__).resolve()]
    return net, paths


def native_source(result, group):
    sources = [result["fault_sources"][f"{group}_{end}"] for end in "ABCD"]
    if not all(source["in_service"] for source in sources):
        raise ValueError("S042 expected the four sources to be online")
    rating = sum(s["values"]["sgn"] for s in sources) / phase.k.BASE
    injection = sum(cmath.rect(s["values"]["m:Ikss:bus1"] * math.sqrt(3) * s["nominal_kv"] / phase.k.BASE,
                              math.radians(s["values"]["m:phii:bus1"])) for s in sources)
    return injection, rating


def sensitivity(path, result, net, limit):
    y = phase.phase_matrix(net)
    fault = "F_I_GENERAL"
    fault_index = net.names.index(fault)
    current, bus_voltages, _, _, _, _ = phase.solve(net, y, fault, "3PH", limit, .5)
    baseline = float(max(abs(current)))
    if abs(baseline - float(result["input"]["abc_fault_ka"])) > 1e-8:
        raise ValueError("Independent ABC re-solve differs from archived result")
    phase_volts = np.concatenate([bus_voltages[name] for name in net.names])
    net_injection = (y @ phase_volts).reshape(-1, 3)
    ib, ip = ((phase.SEQ @ net_injection[index])[0] for index in (phase.k.BESS, phase.k.PV))
    pf_b, rated_b = native_source(result, "BESS")
    pf_p, rated_p = native_source(result, "PV")
    if not (math.isclose(rated_b, net.bess_sn, abs_tol=1e-7) and math.isclose(rated_p, net.pv_sn, abs_tol=1e-7)):
        raise ValueError("PowerFactory and phase-domain source MVA bases differ")

    # Keep the ABC network and the exact zero line-to-line fault boundary.
    # Source replacements are fixed phasors, so their original controllers are not re-solved.
    constraints = np.zeros((2, len(y)), complex)
    at_fault = slice(3*fault_index, 3*fault_index+3)
    constraints[:, at_fault] = phase.BOUNDARY["3PH"]
    system = np.block([[y, constraints.T], [constraints, np.zeros((2, 2))]])
    fault_base = phase.k.BASE / (math.sqrt(3) * 10)

    def fault_current(bess, pv):
        rhs = np.zeros(len(system), complex)
        for i, injection in ((phase.k.BESS, bess), (phase.k.PV, pv)):
            rhs[3*i:3*i+3] = injection * phase.ABC[:, 0]
        solution = np.linalg.solve(system, rhs)
        amps = (constraints[:, at_fault].T @ solution[len(y):]) * fault_base
        return float(max(abs(amps)))

    if not math.isclose(fault_current(ib, ip), baseline, abs_tol=1e-8):
        raise ValueError("Fixed-phasor reconstruction does not match the original ABC fault")
    new_b = abs(pf_b) * ib / abs(ib)
    new_p = abs(pf_p) * ip / abs(ip)
    relative_p = pf_p / pf_b
    phase_p = new_b / abs(new_b) * relative_p / abs(relative_p)
    experiments = [
        ("abc_original", ib, ip),
        ("pv_magnitude_only", ib, new_p),
        ("bess_magnitude_only", new_b, ip),
        ("both_magnitudes", new_b, new_p),
        ("relative_angle_only", ib, abs(ip) * phase_p),
        ("both_magnitudes_and_relative_angle", new_b, abs(new_p) * phase_p),
    ]
    actual = result["fault_current_ka"]
    return [dict(source_line=result["source_line"], limit_pu=limit, variant=case,
                 bess_pu=abs(bess)/net.bess_sn, pv_pu=abs(pv)/net.pv_sn,
                 pv_minus_bess_deg=math.degrees(cmath.phase(pv/bess)),
                 fault_ka=measured, delta_from_original_abc_ka=measured-baseline,
                 pf_original_fault_ka=actual, pf_minus_run_ka=actual-measured, evidence=relative(path))
            for case, bess, pv in experiments for measured in (fault_current(bess, pv),)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=HERE, help="Output CSV directory")
    output = parser.parse_args().out.resolve()
    output.mkdir(parents=True, exist_ok=True)
    archive = NATIVE / "results"
    control_archive = NATIVE / "controls"
    results_path = archive / "summary.json"
    controls_path = control_archive / "summary.json"
    summary = read(results_path)
    if (summary["primary_count"], summary["repeat_count"], len(summary["cases"])) != (14, 2, 16):
        raise ValueError("Expected a complete 14-case result with two repeated cases")
    inputs = [results_path, controls_path]
    net, source_paths = build_circuit()
    inputs.extend(source_paths)
    sensitivity_rows = []
    feeder_rows = []
    for row in summary["cases"]:
        path = archive / row["evidence"]
        result = read(path)
        if not row["valid"] or row["difference_from_archive_ka"] != 0:
            raise ValueError(f"Native evidence does not reproduce the original point: {path}")
        inputs.append(path)
        if "fault_feeder" in result:
            feeder_rows.append(feeder_row(path, result, row["repeat"]))
        for line, limit in CASES:
            if not row["repeat"] and row["source_line"] == line:
                sensitivity_rows += sensitivity(path, result, net, limit)

    controls = read(controls_path)["rows"]
    if len(controls) != 8 or len(sensitivity_rows) != 12 or len(feeder_rows) != 9:
        raise ValueError("Incomplete S042 control, sensitivity or feeder evidence")
    control_rows = []
    for row in controls:
        path = control_archive / row["evidence"]
        inputs.append(path)
        if not row["valid"] or row["rc"] or row["errors"]:
            raise ValueError(f"Invalid native control case: {path}")
        cmd = row["command"]
        control_rows.append(dict(
            source_line=row["line"], variant=row["variant"], method=cmd["iopt_mde"],
            load_flow_initialization=cmd["ildfinit"], current_iteration=cmd["iiterMethod"],
            r_fault_ohm=cmd["Rf"], x_fault_ohm=cmd["Xf"], fault_current_ka=row["fault_current_ka"],
            independent_ldf_target_pu=row["prefault_target_ldf_pu"],
            command_reported_prefault_pu=row["in_command_prefault_pu"],
            target_line_line_kv=row["fault_target_line_kv"], bess_a_pu=row["converter_pu"]["BESS_A"],
            pv_a_pu=row["converter_pu"]["PV_A"], warnings=len(row["warnings"]), evidence=relative(path)))

    write_csv(output / "source_injection_sensitivity.csv", sensitivity_rows)
    write_csv(output / "feeder_impedance.csv", feeder_rows)
    write_csv(output / "fault_method_comparison.csv", control_rows)
    write_csv(output / "inputs_sha256.csv", [
        dict(path=relative(path), sha256=sha256(path.read_bytes()).hexdigest()) for path in sorted(set(inputs))])
    print(f"{len(sensitivity_rows)} source comparisons, {len(feeder_rows)} feeder phasors, "
          f"{len(control_rows)} PF controls. Results: {output}")


if __name__ == "__main__":
    main()
