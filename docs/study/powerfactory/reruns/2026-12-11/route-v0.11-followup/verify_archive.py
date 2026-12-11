"""Verify the TR4 follow-up evidence and freeze its local archival inventory."""

import argparse
import csv
import hashlib
import json
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
BASELINE = {
    "../../2026-12-10/route-v0.11/manifest.json":
        "ab74351df7fc272133768744c41f118f53ad378f91523af04a63863e28720a88",
    "../route-v0.11-b1-sync/manifest.json":
        "7343d3ba6a8d19a67eec4edf37a7fa9c4924a59468d0fcfe566ff3bf2932413a",
    "../route-v0.11-week1-check/manifest.json":
        "a4b467840f97d8c911c0d9cf3a8cb0702f136d95f4437b1aa8f912b016b993e2",
}


def load(relative):
    return json.loads((HERE / relative).read_text(encoding="utf-8-sig"))


def sha(path):
    state = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            state.update(block)
    return state.hexdigest()


def local_links(path):
    for raw in re.findall(r"\]\(([^)]+)\)", path.read_text(encoding="utf-8-sig")):
        link = raw.strip("<>")
        if not link.startswith(("https://", "http://", "#")):
            assert (path.parent / link.split("#", 1)[0]).is_file(), (path.name, link)


def evidence():
    e4 = load("e4/comparison.json")
    assert e4["candidate_cells"] == 44352 and e4["revised"]["scenarios_covered"] == 1848
    assert e4["revised"]["mode_count"] == 5 and e4["revised"]["uncovered_scenarios"] == 0
    harmonic = load("harmonic/verification.json")
    assert len(harmonic["representative_operating_points"]) == 16 and len(harmonic["cases"]) == 114
    assert harmonic["maximum_equation_residual_pu"] < 1e-8
    ground = load("grounding/verification.json")
    assert ground["sweep_rows"] == 2808 and abs(ground["line_c0_all_t4_capacitive_a"] - 49.08) < 0.1
    lvrt = load("lvrt/screening.json")
    assert lvrt["residual_keys"] == 512 and lvrt["combinations"] == 3072
    assert len(load("lvrt/system_fault_review.json")["cases"]) == 7
    system = load("system_rms/system_comparison.json")["cases"]
    assert len(system) == 6 and all(row["uncommanded_pcs_trips"] == 0 for row in system)
    for mode in ("A1", "B1"):
        for sequence in ("motor_start", "motor_staged"):
            case = load(f"system_rms/{sequence}_{mode}.json")
            assert case["metrics"]["all_station_voltage_min_pu"] >= 0.90
            assert all(value == 0 for value in case["metrics"]["pcs_trips"].values())
    for name in ("planned_A1_reclose", "planned_B1_reclose",
                 "unplanned_A1_reclose_resync", "unplanned_B1_reclose_resync"):
        case = load(f"system_rms/{name}.json")
        assert "error" not in case
        limits = {"phase_deg": 10, "frequency_hz": 0.1, "voltage_pu": 0.05}
        assert all(abs(case["metrics"]["pre_reclose_gap"][k]) <= value for k, value in limits.items())
        assert all(signal == 0 for signal in case["metrics"]["pcs_trips"].values())
    subs = load("s7_reacceleration/comparison.json")
    assert subs["planned"] == subs["observed"] == 216 and not subs["missing"]
    assert subs["baseline_status"] == {
        "native RMS complete": 155,
        "native RMS interrupted": 37,
        "fault point not energized in this state": 24,
    }
    assert subs["baseline_passes"] == 42
    assert sum(subs["baseline_status"].values()) == subs["observed"]
    assert subs["static"]["trials"] == 111 and subs["refined"]["trials"] == 37
    assert subs["staged"]["trials"] == 3 and subs["quality_replay"]["trials"] == 2
    with (HERE / "s7_reacceleration/baseline_screen.csv").open(encoding="utf-8-sig", newline="") as table:
        for row in csv.DictReader(table):
            if row["status"] == "native RMS complete":
                assert (HERE / "s7_reacceleration" / row["trace"]).is_file()
            elif row["status"] == "native RMS interrupted":
                assert row["engine_error"]
    for path in HERE.rglob("*.md"):
        local_links(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freeze", action="store_true", help="write the checked manifest")
    args = parser.parse_args()
    for path, expected in BASELINE.items():
        assert sha(HERE / path) == expected
    files = []
    for path in sorted(HERE.rglob("*")):
        if path.is_file() and path != HERE / "manifest.json":
            assert path.suffix not in (".tmp", ".pyc"), path
            files.append({"path": path.relative_to(HERE).as_posix(), "bytes": path.stat().st_size, "sha256": sha(path)})
    manifest = {"format_version": 1, "archive_date": "2026-12-11",
                "baseline_manifests_sha256": BASELINE, "files": files}
    if args.freeze:
        (HERE / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    evidence()
    assert load("manifest.json") == manifest
    print(f"Verified {len(files)} files and the required TR4 follow-up evidence.")


if __name__ == "__main__":
    main()
