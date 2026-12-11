"""Read back the original H7674 case, frequency targets, and new regression archive."""

import argparse
import csv
import hashlib
from itertools import product
import json
import math
from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from regression_summary import verify_expected_cases

PARENTS = {
    "route-v0.11-followup": "e5d8cd312e9938e89cab5b3cca8ee3f16ee845d848d614b14ae1b942bbf79042",
    "route-v0.11-fault-closure": "4dbe68a59a6ecca36db6e38cb1cf0ae0635e04431f6c6b0ef8ab9c2318f0576b",
    "route-v0.11-b1-sync": "7343d3ba6a8d19a67eec4edf37a7fa9c4924a59468d0fcfe566ff3bf2932413a",
}
PCS = ("BESS_A", "BESS_B", "BESS_C", "BESS_D")
SITES = (
    "BUS_NEW_35_I", "BUS_NEW_35_II", "BUS_LOAD_35_I",
    "BUS_LOAD_35_II", "BUS_LOAD_10_I", "BUS_LOAD_10_II",
)
SELECTED = 0.025


def sha(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def location(mode, mp, step):
    def num(value):
        return f"{value:g}".replace(".", "p")

    return ROOT / "t4" / f"mp{num(mp)}_step{num(step)}" / f"unplanned_{mode}.json"


def waves(path):
    with path.with_suffix(".csv").open(encoding="utf-8-sig", newline="") as stream:
        return [{key: float(value) for key, value in row.items()} for row in csv.DictReader(stream)]


def frequency_tests():
    original = load(ROOT.parent / "route-v0.11-followup/system_rms/unplanned_B1.json")
    base_a1 = load(location("A1", 0.04, 0.005))
    base_b1 = load(location("B1", 0.04, 0.005))
    cases = [("A1", 0.04, 0.005), ("B1", 0.04, 0.005), ("B1", 0.03, 0.005),
             ("B1", 0.028, 0.005), ("B1", SELECTED, 0.005),
             ("B1", 0.04, 0.0025), ("B1", SELECTED, 0.0025)]
    maxima = {}
    for mode, mp, step in cases:
        path = location(mode, mp, step)
        record = load(path)
        assert record["source_pfd_sha256"] == original["source_pfd_sha256"]
        assert record["operating_point"] == original["operating_point"]
        assert record["capacitor_steps"] == original["capacitor_steps"]
        assert record["integration"] == {"step_s": step, "stop_s": 8.0}
        assert record["controller"] == mode
        assert record["frequency_study"]["nonconvergence_count"] == 0
        assert record["operating_point"]["hour"] == 7674
        assert record["operating_point"]["mode"] == "T4-M19"
        command = next(row for row in record["native_commands"] if row["command"] == "ComSim")
        assert command["rc"] == 0 and not command["errors"]
        event, = command["switching_event_messages"]
        assert "500:000 ms" in event and "SW_PCC_MINE_35" in event and "打开" in event
        baseline = base_b1 if mode == "B1" else base_a1
        initial = record["metrics"]["prefault_pcc_mw_mvar"]
        for actual, reference in zip(initial, baseline["metrics"]["prefault_pcc_mw_mvar"]):
            assert math.isclose(actual, reference, abs_tol=0.0002)
        for unit in PCS:
            values = record["parameters"][unit]
            assert math.isclose(values["mp"], mp, abs_tol=1e-12)
            reference = baseline["parameters"][unit]
            assert values.keys() == reference.keys()
            for key in values.keys() - {"mp"}:
                assert math.isclose(values[key], reference[key], abs_tol=2e-7), (mode, mp, unit, key)
        if step == 0.0025:
            assert record["frequency_study"]["power_balance_channels"]
        trace = waves(path)
        assert math.isclose(trace[-1]["time_s"], 8.0, abs_tol=step)
        after = [row for row in trace if row["time_s"] >= 0.5]
        assert max(abs(row["pcc_p_mw"]) for row in after if row["time_s"] >= 0.55) < 0.01
        assert min(row[f"{site}_u_pu"] for row in after for site in SITES) >= 0.9
        vals = product(after, PCS)
        frequency = max(abs(row[f"{unit}_frequency_hz"] - 50) for row, unit in vals)
        assert frequency <= 0.5
        assert math.isclose(frequency, record["metrics"]["max_frequency_abs_deviation_hz"], abs_tol=1e-9)
        assert all(row[f"{unit}_trip"] < 0.5 for row in trace for unit in PCS)
        assert max(math.hypot(row[f"{unit}_p_mw"], row[f"{unit}_q_mvar"])
                   for row in after for unit in PCS) < 25.2
        maxima[mode, mp, step] = frequency

    a1 = maxima["A1", 0.04, 0.005]
    baseline = maxima["B1", 0.04, 0.005]
    selected = maxima["B1", SELECTED, 0.005]
    fine = maxima["B1", SELECTED, 0.0025]
    assert 0.042 < 1 - baseline / a1 < 0.044
    assert selected <= 0.7 * a1 and fine <= 0.7 * a1
    assert 1 - maxima["B1", 0.028, 0.005] / a1 < 0.30
    assert 1 - maxima["B1", 0.03, 0.005] / a1 < 0.30
    assert abs(fine - selected) < 0.0001
    return len(cases), 100 * (1 - selected / a1)


def local_links():
    for path in ROOT.rglob("*.md"):
        text = path.read_text(encoding="utf-8-sig")
        assert not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text), path
        for target in re.findall(r"\]\(([^)]+)\)", text):
            if not target.startswith(("https://", "http://", "#")):
                assert (path.parent / target.strip("<>").split("#", 1)[0]).is_file(), (path.name, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freeze", action="store_true")
    args = parser.parse_args()
    for name, digest in PARENTS.items():
        assert sha(ROOT.parent / name / "manifest.json") == digest, name
    frequency_count, improvement = frequency_tests()
    tested = verify_expected_cases(root=ROOT, require_pass=True)
    assert tested["all_pass"] and tested["expected_cases"] == tested["passing_cases"] == 14

    manifest_path = ROOT / "manifest.json"
    inventory = []
    for path in sorted(ROOT.rglob("*")):
        if path.is_file() and path != manifest_path:
            assert path.suffix not in (".tmp", ".pyc"), path
            inventory.append({"path": path.relative_to(ROOT).as_posix(),
                              "size": path.stat().st_size, "sha256": sha(path)})
    manifest = {"date": "2026-12-11", "parent_manifests_sha256": PARENTS, "files": inventory}
    if args.freeze:
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    local_links()
    assert load(manifest_path) == manifest
    print(f"Verified {len(inventory)} files, {frequency_count} frequency cases and "
          f"{tested['passing_cases']} native fault regressions. Peak improvement {improvement:.2f}%.")


if __name__ == "__main__":
    main()
