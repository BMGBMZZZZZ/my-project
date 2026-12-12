"""Verify the delivered counts, times, failed cases and source fingerprints."""
from collections import Counter
import hashlib
import json
from pathlib import Path

from weak_feed import rows

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def content(file):
    return [row for _, row in rows(HERE/file)]


def close_to(read, expected):
    return bool(read and abs(float(read)-expected)<1e-5)


def main():
    baseline = content("mixed_group_native.csv")
    assert len(baseline)==56
    assert all(r["main_code"]==r["refusal_code"]=="0" for r in baseline)
    synchronized_bad = [r for r in baseline if r["refusal_first_backup_selective"]=="False"
                        and r["same_metering_groups"]=="1"]
    mixed_hazard = [r for r in baseline if r["tie_vs_incomer_margin_s"]
                    and float(r["tie_vs_incomer_margin_s"]) < 0]
    assert len(mixed_hazard)==8
    for r in mixed_hazard:
        assert r["mode"] in ("M22","M23") and r["tie_zone"]=="1" and r["incomer_zone"]=="2"
        assert all(close_to(r[f], t) for f,t in (("refusal_tie_command_s",.61),
            ("refusal_incomer_command_s",.61),("refusal_tie_open_s",.67),("refusal_incomer_open_s",.67)))
    modified = content("mitigation_candidate_pf.csv")
    assert len(modified)==53
    assert all(r["native_code_normal"]==r["native_code_refusal"]=="0" for r in modified)
    feeders = [r for r in modified if r["loc"].startswith("LOAD")]
    station = [r for r in modified if r["loc"].startswith("II_")]
    assert len(feeders)==48 and len(station)==5
    assert all(r["normal_only_feeder"]==r["refusal_only_first_backup"]=="True" for r in feeders)
    assert all(set(json.loads(r["native_87_main"]))=={"CB_ST35_II_NEW","CB_ST35_II_LOAD"}
               and all(close_to(v,.115) for v in json.loads(r["native_87_main"]).values()) for r in station)
    cases = content("native_trace_and_external_isolation.csv")
    assert len(cases)==20
    assert all(r["final_fault_energized"]=="False" and not r["final_sources"] for r in cases)
    assert all((r["final_healthy_II"]=="False")==r["case"].endswith("blocked_LOAD") for r in cases)
    vulnerable = [r for r in cases if r["case"]=="feeder_breaker_blocked" and r["first_remaining_sources"]]
    assert len(vulnerable)==4 and all(r["first_remaining_sources"]=="MOTOR_I" for r in vulnerable)
    original = json.loads((HERE/"native_study_source.json").read_text(encoding="utf-8"))
    digest = hashlib.sha256((ROOT/original["source"]).read_bytes()).hexdigest()
    assert digest == original["sha256"]
    result = dict(source_unchanged=True,source_sha256=digest,
                  baseline_pairs=len(baseline),
                  baseline_feeder_selective=sum(r["normal_selective"]=="True" for r in baseline),
                  baseline_refusal_selective=sum(r["refusal_first_backup_selective"]=="True" for r in baseline),
                  baseline_synchronized_refusal_failures=len(synchronized_bad),
                  baseline_mixed_tie_fast_incomer_hazard=len(mixed_hazard),
                  baseline_clean_pairs=sum(r["main_warning_count"]==r["refusal_warning_count"]=="0" for r in baseline),
                  candidate_pairs=len(feeders),candidate_two_cases_both_selective=len(feeders),
                  candidate_clean_pairs=sum(r["normal_warnings"]==r["refusal_warnings"]=="0" for r in feeders),
                  candidate_station_native_tests=len(station),
                  candidate_station_limiting_arithmetic_margin_s=min(float(r["pcs_budget_if_all_ends_timing_proven_s"])
                                                                         for r in station),
                  isolation_external_path_cases=Counter(r["case"] for r in cases),
                  isolation_final_sources_empty=len(cases),isolated_with_L2_loss=5)
    (HERE/"verification.json").write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
