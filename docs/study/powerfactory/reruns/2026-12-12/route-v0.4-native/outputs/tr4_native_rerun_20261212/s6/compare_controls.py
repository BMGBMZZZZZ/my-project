"""Compare supported short-circuit command options at the two S042 anomaly points."""

import argparse
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rerun_faults import CARDS, SOURCE, SOURCE_SHA256, digest, input_rows, run_case, save


# PF 2024 User Manual §25.4.9 documents one Current Iteration switch.
# The archived S2 native probe exercised both values of that switch.
VARIANTS = (
    ("complete_baseline", "complete", {"iiterMethod": 1, "ildfinit": 1}),
    ("complete_iteration_off", "complete", {"iiterMethod": 0, "ildfinit": 1}),
    ("complete_nominal_init", "complete", {"iiterMethod": 1, "ildfinit": 0}),
    ("iec2016_max_same_model", "iec_max", {}),
)
ROWS = (1014, 1038)


def evaluate(output, rows):
    sys.path.insert(0, str(CARDS))
    from scan import FaultBank, PF, engine, value

    db = output / "db"
    db.mkdir()
    os.environ["PATH"] = str(PF) + os.pathsep + os.environ["PATH"]
    os.environ["POWERFACTORY_HOME"] = str(PF)
    print(f"Connecting to PF in {db}", flush=True)
    results = []
    with os.add_dll_directory(str(PF)):
        app, pf = engine(db)
        if str(pf.__version__) != "24.0.2" or app.GetActiveProject() or app.GetCurrentUser().GetContents("*.IntPrj", 1):
            raise RuntimeError("Unexpected PF version or non-empty library")
        save(output / "connection.json", dict(workspace=str(db), pf_version=str(pf.__version__)))
        bank = FaultBank(app)
        for row in rows:
            line = row["pf_source_line"]
            for name, method, overrides in VARIANTS:
                print(line, name, flush=True)
                # All four variants prepare the same complete-method model and pre-fault case.
                # The IEC variant changes only the short-circuit command, including IEC maximum.
                record = run_case(bank, pf, value, row, command_method=method, command_overrides=overrides)
                filename = f"{line}_{name}.json"
                save(output / filename, record)
                after = record.get("target_fault", {}).get("values", {})
                sources = record.get("fault_sources", {})
                results.append(dict(
                    line=int(line), variant=name, command=record["command"], target=record["command_target"],
                    prefault_target_ldf_pu=record["prefault"]["target"]["values"].get("m:u"),
                    valid=record.get("valid"), rc=record.get("rc"), fault_current_ka=record.get("fault_current_ka"),
                    in_command_prefault_pu=after.get("m:upref"), fault_target_pu=after.get("m:u"),
                    fault_target_line_kv=after.get("m:Ul"),
                    converter_pu={k: v["fault_current_pu"] for k, v in sources.items()},
                    warnings=record.get("warnings", []), errors=record.get("errors", []), evidence=filename))
                save(output / "summary.json", dict(planned=2 * len(VARIANTS), source_sha256=SOURCE_SHA256, rows=results))
        app.ResetCalculation()
        bank.project.Deactivate()
    if digest(SOURCE) != SOURCE_SHA256:
        raise RuntimeError("Frozen T4 source fingerprint changed")
    print(output, flush=True)
    baseline = [r for r in results if r["variant"] == "complete_baseline"]
    return all(r["valid"] and r["rc"] == 0 and not r["errors"] for r in baseline)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="New output directory. Defaults to a fresh directory in TEMP.")
    parser.add_argument("--check", action="store_true", help="Validate source and cases without loading PF.")
    args = parser.parse_args()
    by_line = {int(row["pf_source_line"]): row for row in input_rows()}
    rows = [by_line[line] for line in ROWS]
    if any(row["section"] != "S042" or row["pcs_limit_pu"] != "1.5" for row in rows):
        raise ValueError("Unexpected S042 diagnostic inputs")
    if args.check:
        print("Validated", len(rows) * len(VARIANTS), "points across",
              ", ".join(name for name, _, _ in VARIANTS))
        return 0
    output = args.out.resolve() if args.out else Path(tempfile.mkdtemp(prefix="tr4_s042_controls_")).resolve()
    if args.out:
        output.mkdir(parents=True, exist_ok=False)
    return 0 if evaluate(output, rows) else 1


if __name__ == "__main__":
    sys.exit(main())
