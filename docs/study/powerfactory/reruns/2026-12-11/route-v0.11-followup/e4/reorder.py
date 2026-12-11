"""Recompute the full T4 candidate matrix and E4 cover with the verified S circle."""

import argparse
import csv
import importlib.util
import json
from pathlib import Path
import sys


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def matrix(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        columns = next(reader)[6:]
        return {(row[0], name.rstrip("*")): value
                for row in reader for name, value in zip(columns, row[6:])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--reuse-e3", action="store_true")
    args = parser.parse_args()
    root, out = args.workspace.resolve(), args.output.resolve()
    repo = root / "TR4_T4_my-project"
    inputs = root / "outputs/tr4_t4_20261210_094015/ci_inputs_20261210"
    archived = root / "outputs/tr4_week1/source/verified_route_v02/qcircle/engine_recheck.py"
    results = repo / "docs/study/results"
    spec = importlib.util.spec_from_file_location("prior_s_circle", archived)
    study = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(study)
    study.REPO, study.INPUTS, study.RESULTS = repo, inputs, results
    study.setup(True)
    from perunit_study import e3, e4

    cases, sections = inputs / "cases", inputs / "sections"
    out.mkdir(parents=True, exist_ok=True)
    sys.stdout.reconfigure(errors="backslashreplace")
    if not args.reuse_e3:
        print("Recomputing all T4 candidate cells with the S circle", flush=True)
        e3.run(cases, sections, out / "e3", config=study.cfg, topologies=("T4",), processes=1)
    print("Selecting the T4 cover and comparing it with the archived E4 result", flush=True)
    revised = e4.run(out / "e3", cases, sections, out / "e4", config=study.cfg,
                     topologies=("T4",), with_motor_start=False)
    old = read_json(results / "e4/summary.json")
    before = matrix(results / "e3/T4/matrix.csv")
    after = matrix(out / "e3/T4/matrix.csv")
    assert set(before) == set(after)
    changed = [(row, mode, before[row, mode], after[row, mode])
               for row, mode in before if before[row, mode] != after[row, mode]]
    with (out / "changed_cells.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("scenario", "mode", "old_cell", "revised_cell"))
        writer.writerows(changed)
    summary = {}
    for label, reading in (("old", old), ("revised", revised)):
        t4 = reading["topologies"]["T4"]
        summary[label] = {name: t4[name] for name in (
            "mode_count", "base_modes", "scenarios", "scenarios_covered", "switch_count",
            "margin", "uncovered_scenarios", "with_grid",
        ) if name in t4}
        summary[label]["modes"] = [mode["mode"] for mode in t4["modes"]]
    summary["candidate_cells"] = len(after)
    summary["eligible_cells"] = sum(bool(text) for text in after.values())
    summary["changed_cells"] = len(changed)
    summary["new_passes"] = sum(not before[k].startswith("P|") and after[k].startswith("P|") for k in after)
    summary["lost_passes"] = sum(before[k].startswith("P|") and not after[k].startswith("P|") for k in after)
    (out / "comparison.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
