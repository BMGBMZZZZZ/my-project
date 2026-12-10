"""Verify this research archive offline with Python 3.9+ (standard library only)."""
import argparse
from collections import Counter
import csv
from functools import lru_cache
import gzip
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import re
import sys


def require(condition, message):
    if not condition:
        raise ValueError(message)


def safe_relative(name):
    require(isinstance(name, str) and name, "Empty or invalid relative path")
    path = PurePosixPath(name)
    require(not path.is_absolute() and name == path.as_posix() and
            not any(part in ("", ".", "..") for part in path.parts) and
            not any(ch in name for ch in ("\\", ":", "\0")), f"Unsafe relative path: {name}")
    return name


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class Archive:
    def __init__(self, root):
        self.root = Path(root).resolve(strict=True)

    def path(self, name):
        path = self.root.joinpath(*PurePosixPath(safe_relative(name)).parts)
        require(self.root in path.resolve().parents, f"Path leaves archive: {name}")
        return path

    def open_text(self, name):
        path = self.path(name)
        if path.is_file():
            return path.open(encoding="utf-8-sig", newline="")
        packed = self.path(name + ".gz")
        if packed.is_file():
            return gzip.open(packed, "rt", encoding="utf-8-sig", newline="")
        raise FileNotFoundError(name)

    @lru_cache(maxsize=48)
    def rows(self, name):
        with self.open_text(name) as handle:
            reader = csv.DictReader(handle)
            require(reader.fieldnames and len(set(reader.fieldnames)) == len(reader.fieldnames),
                    f"Missing or duplicated CSV column: {name}")
            data = list(reader)
            require(all(None not in row and None not in row.values() for row in data),
                    f"Incomplete CSV row: {name}")
            return data

    def data(self, name):
        with self.open_text(name) as handle:
            return json.load(handle)

    def verify_manifest(self):
        manifest = self.data("manifest.json")
        expected = {}
        require(isinstance(manifest.get("files"), list) and manifest["files"], "Empty manifest")
        for entry in manifest["files"]:
            name = safe_relative(entry["path"])
            require(name not in expected and name != "manifest.json", f"Duplicate or self-referencing manifest path: {name}")
            require(type(entry["bytes"]) is int and entry["bytes"] >= 0 and
                    isinstance(entry["sha256"], str) and re.fullmatch("[0-9a-f]{64}", entry["sha256"]),
                    f"Invalid manifest row: {name}")
            file = self.path(name)
            require(file.is_file() and file.stat().st_size == entry["bytes"] and sha256(file) == entry["sha256"],
                    f"Size or SHA-256 mismatch: {name}")
            expected[name] = entry["sha256"]
        actual = {p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file()}
        delta = actual.symmetric_difference(set(expected) | {"manifest.json"})
        require(not delta, f"Files outside or missing from manifest: {sorted(delta)}")
        return len(expected)


def select_one(rows, **conditions):
    matches = [r for r in rows if all(r.get(k) == v for k, v in conditions.items())]
    require(len(matches) == 1, f"Expected one row for {conditions!r}, got {len(matches)}")
    return matches[0]


def close(observed, expected, tolerance=0.005):
    actual = float(observed)
    require(math.isfinite(actual) and abs(actual - expected) <= tolerance,
            f"Expected {expected} within {tolerance}, got {observed}")


def true(value):
    require(value in ("True", "False", "0", "1"), f"Unexpected boolean value: {value}")
    return value in ("True", "1")


PF_RUN = "schemes_pf/run_20261210_193331_959568/"


def check_registers(archive):
    t4 = archive.rows("工况登记.csv")
    require([r["case_id"] for r in t4] == [f"C-T4-{i:03d}" for i in range(1, 45)], "T4 register IDs")
    columns = {
        "line_end_flows.csv": ("mode", "section", "event", "line"),
        "cases.csv": ("mode_id", "section_id", "event_id"),
        "faults.csv": ("section", "fault_bus", "fault", "stage", "neg_strategy"),
        "ats_locked_rotor.csv": ("section", "prefault_mode", "transfer_mode", "outage", "motor")
    }
    keys = set()
    for r in t4:
        source, key = r["source_file"], r["source_key"]
        require((source, key) not in keys, "Duplicate T4 source key")
        keys.add((source, key))
        name = PurePosixPath(source).name
        if name in columns:
            values = key.split(" / ")
            require(len(values) == len(columns[name]), f"Invalid source key: {key}")
            select_one(archive.rows(source), **dict(zip(columns[name], values)))
        else:
            gaps = {"rms_summary.csv": "", "rms_summary_mid_gap.csv": " / gap 0.70 s",
                    "rms_summary_long_gap.csv": " / gap 1.00 s"}
            require(name in gaps, f"Unexpected register source: {source}")
            match = re.fullmatch(r"Ta=(\d+\.\d+) s / torque exponent (\d+\.\d+)" + re.escape(gaps[name]), key)
            require(match, f"Invalid RMS source key: {key}")
            select_one(archive.rows(source), tag_s=match[1], torque_exponent=match[2])

    schemes = archive.rows("两方案工况登记.csv")
    require(len(schemes) == 18 and Counter(r["图号"] for r in schemes) == {"5.2-2": 7, "5.2-7": 11},
            "18 drawing register case IDs or drawing counts")
    drawn = set()
    for i, r in enumerate(schemes, 1):
        require(r["工况"] == f"D{r['图号'][-1]}-{i:03d}", f"Unexpected drawing case ID: {r['工况']}")
        source, key = r["数据文件"], r["行键"]
        require((source, key) not in drawn, "Duplicate drawing source key")
        drawn.add((source, key))
        pairs = [p.split("=", 1) for p in key.split(" / ")]
        require(all(len(p) == 2 for p in pairs) and len(dict(pairs)) == len(pairs), f"Invalid drawing source key: {key}")
        select_one(archive.rows(source), **dict(pairs))


def check_native(archive):
    faults = archive.rows(PF_RUN + "faults.csv")
    audit = archive.data(PF_RUN + "audit.json")
    counts = {"S2_Drawing2": 30, "S2_Drawing2_Split": 28, "S2_R2": 30, "S7_Drawing7": 16, "S7_Drawing7_Split": 12}
    require(Counter(r["project"] for r in faults) == counts and set(audit["topologies"]) == set(counts), "PF topology counts")
    commands = audit["commands"]
    require([c["row"] for c in commands] == list(range(1, 117)), "PF command numbering")
    require(all(c["rc"] == 0 and c["errors"] == [] and c["warnings"] == [] for c in commands),
            "PF command error or warning")
    require(len({(r["project"], r["fleet"], r["limit_pu"], r["fault_bus"]) for r in faults}) == 116, "PF point keys")
    for name, t in audit["topologies"].items():
        split = name.endswith("_Split")
        if name.startswith("S2"):
            bus = "H" if name == "S2_R2" else "S"
            require(t["switches"] == {"BC35": int(not split), "BC10": 0}, f"Switches {name}")
            for i in (1, 2):
                tx = t["transformers"][f"T{i}"]
                require((tx["hv"], tx["lv"], tx["sn"]) == (f"{bus}{i}", f"L{i}", 25), f"Transformer {name}")
            section = {1: "S1", 2: "S1", 3: "S2", 4: "S2"}
        else:
            require(not t["transformers"] and t["switches"] == {"PCC": 0, "BC10": int(not split)}
                    and t["switch_terminals"]["PCC"] == ["GRID", "L2"], f"S7 grid connection {name}")
            section = {1: "L1", 2: "L1"}
        for i, side in section.items():
            for unit in ("PV", "ESS"):
                require(t["lines"][f"C_{unit}{i}"][:2] == [side, f"{unit}{i}"], f"Collector {name}/{unit}{i}")
    for r in faults:
        require(float(r["ik_ka"]) > 0 and 0 < float(r["pre_fault_voltage_pu"]) < 2 and r["warnings"] == "0", "Invalid PF row")
        dead = r["project"].endswith("_Split") and (r["project"].startswith("S7") or r["fleet"] == "single_ess2_sensitivity")
        require(true(r["right_energized"]) == (not dead) and not (dead and r["fault_bus"] == "X2"), "PF section-II state")
    for project, fleet, bus, expected in [
        ("S2_Drawing2", "blackstart", "X1", 3.035058), ("S2_R2", "blackstart", "X1", 3.039929),
        ("S2_Drawing2_Split", "blackstart", "X2", 1.514786),
        ("S7_Drawing7", "blackstart", "X1", 0.604831), ("S7_Drawing7", "all_ess", "X1", 1.209669)]:
        r = select_one(faults, project=project, fleet=fleet, fault_bus=bus, limit_pu="1.1")
        close(r["ik_ka"], expected, 0.000002)


def check_annual_and_differential(archive):
    hours = 0
    for regime, mode in [("grid", "G01"), ("island", "I01")]:
        for scenario in ("base", "stress"):
            a = archive.data(f"scheme7/load_{regime}_{scenario}.json")
            require((a["regime"], a["scenario"], a["mode"], a["hours"], a["nonconverged_h"])
                    == (regime, scenario, mode, 8760, 0), f"Annual run {regime} {scenario}")
            hours += a["hours"]
    require(hours == 35040, "Annual run total")
    ends = archive.rows("mode_checks/es2_two_ends.csv")
    require(len({(r["scheme"], r["state"], r["segment_fraction"], r["location"], r["fault"]) for r in ends}) == len(ends) == 150,
            "Differential test keys")
    good = [r for r in ends if true(r["converged"])]
    bad = [r for r in ends if not true(r["converged"])]
    require(len(good) == 148 and len(bad) == 2, "Differential convergence")
    require(all(r["scheme"] == "S2" and r["state"] == "island_all_storage" and r["location"] == "S1" and
                r["fault"] == "2ph" and not true(r["internal"]) and not r["diff_max_a"] for r in bad), "Failed test boundary")
    internal = [r for r in good if true(r["internal"])]
    external = [r for r in good if not true(r["internal"])]
    require(len(internal) == 30 and len(external) == 118 and max(float(r["diff_max_a"]) for r in external) < 0.000006,
            "Ideal CT differential coverage")
    for scheme, target in [("S2", 785.66), ("S7", 523.72)]:
        close(min(float(r["diff_max_a"]) for r in internal if r["scheme"] == scheme), target)


def check_windows(archive):
    s2 = archive.rows("scheme2/windows.csv")
    direct = [r for r in s2 if r["variant"] == "drawing2_direct"]
    require(len(direct) == 61 and sum(true(r["within_window"]) for r in direct) == 44, "S2 drawing 2 protection windows")
    high = archive.rows("scheme2/high_resistance_windows.csv")
    for plan, relay, rf, available in [("A", "FX1", "1000", True), ("A", "LF1", "1000", False),
                                        ("B", "FX1", "1000", True), ("B", "LF1", "1000", True),
                                        ("B", "FX1", "3000", False), ("B", "LF1", "3000", False)]:
        row = select_one(high, plan=plan, relay=relay, rf_ohm=rf)
        require(true(row["feasible_all_rf"]) == available and
                (1.5 * float(row["all_rf_external_max_ct_a"]) <= float(row["hi_a"])) == available, "S2 high-R window")
        close(row["hi_a"], float(row["end_min_ct_a"]) / 1.5, 1e-7)
    s7 = archive.rows("mode_checks/s7_common_windows.csv")
    for relay, lower, upper in [("FX1", 213.92, 314.28), ("LF1", 465.54, 323.25), ("BC10", 465.16, 324.44)]:
        row = select_one(s7, relay=relay)
        require(row["states"] == "G01|I01_2ESS|I01_ES2", "S7 three-mode window coverage")
        close(row["floor_a"], lower)
        close(row["ceiling_a"], upper)
    split = select_one(archive.rows("scheme7/windows.csv"), layout="drawing_5_2_7", state="Iopen_ES2", relay="FX1", formula="F-3")
    close(split["lower_A"], 213.92)
    close(split["upper_A"], 166.82)
    ceilings = archive.rows("mode_checks/s7_load_ceiling.csv")
    keys = {(state, relay, "B-1" if relay == "BC10" else "F-3")
            for state, relays in [("I01_ES2", ("LF1", "FX1", "BC10")), ("Iopen_ES2", ("LF1", "FX1"))]
            for relay in relays}
    require(len(ceilings) == len(keys) == 5 and {(r["state"], r["relay"], r["formula"]) for r in ceilings} == keys,
            "Single-ESS load ceiling keys")
    load_factor = 1.2 * 1.5 / 0.95
    for row in ceilings:
        source = select_one(archive.rows("scheme7/windows.csv"), layout="drawing_5_2_7", state=row["state"],
                            relay=row["relay"], formula=row["formula"])
        require(true(source["samples_complete"]) and row["fault_sample"] == source["controlling_sample"],
                "Incomplete or mismatched single-ESS fault sample")
        reference = float(source["ILmax_A"])
        pickup = float(source["min_current_A"]) / 1.5
        load = pickup / load_factor
        reduction = max(0.0, reference - load)
        close(row["load_factor"], load_factor, 1e-10)
        close(row["reference_peak_load_A"], reference, 1e-7)
        close(row["ct_min_fault_A"], float(source["min_current_A"]), 1e-7)
        close(source["lower_A"], load_factor * reference, 1e-7)
        close(source["upper_A"], pickup, 1e-7)
        close(row["pickup_ceiling_A"], pickup, 1e-7)
        close(row["max_load_at_fixed_fault_A"], load, 1e-7)
        close(row["reduction_from_reference_A"], reduction, 1e-7)
        close(row["reduction_from_reference_pct"], 100 * reduction / reference, 1e-7)
        if row["state"] == "Iopen_ES2":
            close(load, {"LF1": 96.80, "FX1": 88.04}[row["relay"]])
    ground = archive.rows("scheme7_ground/windows.csv")
    for plan, lo, hi in [("coil", 1.666, 2.172), ("low_r", 1.660, 4.256)]:
        r = select_one(ground, grounding=plan, rf_ohm="1000")
        close(r["lower_A"], lo, 0.001)
        close(r["upper_A"], hi, 0.001)
        close(r["lower_A"], 1.5 * float(r["max_external_ct_A"]), 1e-7)
        close(r["upper_A"], float(r["end_ct_min_A"]) / 1.5, 1e-7)
    coverage = archive.data("mode_checks/zone_cover.json")
    for scheme, all_windows, subset, partitions in [("S2", 54, 41, 52), ("S7", 62, 32, 15)]:
        q = coverage[scheme]
        require((q["common_numeric_functions"], q["individually_feasible_in_every_state"],
                 q["partitions_tested"], q["minimum_groups_for_feasible_subset"]) ==
                (all_windows, subset, partitions, 1), f"Scope of the feasible subset: {scheme}")
        require(all(n > 0 for n in q["single_state_empty_windows"].values()), f"Single-state infeasibility: {scheme}")
    s2_trials = archive.rows("scheme2/sample_results.csv")
    drawing = [r for r in s2_trials if r["variant"] == "drawing2_direct"]
    require(len(drawing) == 960 and sum(true(r["converged"]) for r in drawing) == 948, "S2 original convergence boundary")
    s7_trials = archive.rows("scheme7/faults.csv")
    require(len(s7_trials) == 1792 and sum(true(r["converged"]) for r in s7_trials) == 1736,
            "S7 original convergence boundary")
    for scheme, failed in [("scheme2", 12), ("scheme7", 56)]:
        reruns = archive.rows(scheme + "/blocked_pv_counterfactual.csv")
        require(len(reruns) == failed and all(true(r["solved"] if scheme == "scheme2" else r["paired_ok"]) for r in reruns), f"PV-blocked conditional evidence: {scheme}")


def check_evidence(archive):
    check_registers(archive)
    check_native(archive)
    check_annual_and_differential(archive)
    check_windows(archive)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    archive = Archive(args.root)
    count = archive.verify_manifest()
    check_evidence(archive)
    print(f"Verified {count} file sizes and SHA-256 hashes, and all 44 + 18 register keys.")
    print("PF: 116 successful three-phase cases (86 drawing, 30 R2); 5 topologies, no errors or warnings.")
    print("Annual operating hours: 35,040. Ideal-CT trials converged: 148/150.")
    print("Verified S2/S7 windows and the split-bus, convergence and eligible-function subset boundaries.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, TypeError, csv.Error) as error:
        print(f"Archive verification failed: {error}", file=sys.stderr)
        sys.exit(1)
