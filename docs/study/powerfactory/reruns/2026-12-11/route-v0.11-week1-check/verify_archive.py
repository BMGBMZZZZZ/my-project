"""Verify the first-week completion check and the extra REGFM RMS evidence."""

import argparse
import csv
import hashlib
import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
PREDECESSORS = {
    "../../2026-12-10/route-v0.11/manifest.json":
        "ab74351df7fc272133768744c41f118f53ad378f91523af04a63863e28720a88",
    "../route-v0.11-b1-sync/manifest.json":
        "7343d3ba6a8d19a67eec4edf37a7fa9c4924a59468d0fcfe566ff3bf2932413a",
}


def json_file(name):
    return json.loads((HERE / name).read_text(encoding="utf-8-sig"))


def sha256(path):
    sha = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def check_evidence():
    original = json_file("week1_recheck.json")
    actions = original["archive_and_test_commands"]
    assert len(actions) == 8 and all(entry["exit_code"] == 0 for entry in actions)
    assert original["patch_reapplied_normalized_text_identical"]
    assert len(original["source_pfd_sha256"]) == 2 and len(original["attachments_sha256"]) == 6
    rms = json_file("regfm_acceptance.json")
    cases = {entry["case"]: entry for entry in rms["cases"]}
    assert set(cases) == {"a1_droop", "b1_droop", "b1_no_event", "b1_fault_k11",
                          "b1_sustained_limit", "b1_low_voltage_timer"}
    for name, entry in cases.items():
        assert "error" not in entry
        assert all(c["rc"] == 0 and not c["errors"] for c in entry["native_commands"])
        with (HERE / f"{name}.csv").open(encoding="utf-8-sig", newline="") as source:
            assert sum(1 for _ in csv.DictReader(source)) == entry["rows"]
    assert cases["b1_no_event"]["metrics"]["10s_channel_peak_to_peak"]["voltage_pu"] < 1e-5
    limit = cases["b1_sustained_limit"]["metrics"]
    assert limit["voltage_pu"][0] > 0.3 and limit["hold_s"] > 2.0 and limit["trip_signal_max"] == 0
    assert abs(cases["b1_fault_k11"]["metrics"]["fault_current_ka"][0] - 1.82905) < 0.001
    assert abs(cases["b1_low_voltage_timer"]["metrics"]["trip_delay_s"] - 2.0) < 0.01
    for name in ("a1_droop", "b1_droop"):
        assert abs(cases[name]["metrics"]["delta_hz"]) < 0.0005
    assert abs(rms["prior_fault_frequency_only_recovery_after_clear_s"]["fault_h2_10ms"] - 1.032) < 0.002


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freeze", action="store_true", help="record this verified archive")
    args = parser.parse_args()
    check_evidence()
    for name, digest in PREDECESSORS.items():
        assert sha256(HERE / name) == digest, name
    files = [
        {"path": path.relative_to(HERE).as_posix(), "bytes": path.stat().st_size, "sha256": sha256(path)}
        for path in sorted(HERE.rglob("*")) if path.is_file() and path != HERE / "manifest.json"
    ]
    actual = {"format_version": 1, "archive_date": "2026-12-11",
              "predecessor_manifest_sha256": PREDECESSORS, "files": files}
    if args.freeze:
        (HERE / "manifest.json").write_text(json.dumps(actual, indent=2) + "\n", encoding="utf-8")
    assert json_file("manifest.json") == actual
    print(f"Verified {len(files)} files, 6 extra native RMS runs, and the first-week audit logs.")


if __name__ == "__main__":
    main()
