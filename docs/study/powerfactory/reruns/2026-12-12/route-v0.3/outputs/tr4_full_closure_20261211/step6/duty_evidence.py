"""Create line-numbered, quality-classified evidence from the Step 6 run."""
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
CARDS = HERE.parents[1] / "tr4_v03_20261211/t4_module_cards"
PFD = HERE.parents[1] / "tr4_archive/TR4-PF-v0.11-2026-12-11/inputs/T4/TR4_T4_PF2024_IEC018.pfd"


def read(name):
    with (HERE / name).open(encoding="utf-8-sig", newline="") as handle:
        return [dict(row, source_line=line) for line, row in enumerate(csv.DictReader(handle), 2)]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def warning_group(entries):
    flags = (
        ("iteration", any("未收敛" in line for line in entries)),
        ("iec_eq_frequency_250ms", any("Tb>250ms" in line for line in entries)),
    )
    if not entries:
        return "no_warning"
    return "+".join(label for label, present in flags if present) or "other"


def group_stats(rows, fields, eligible):
    selected = [row for row in rows if eligible(row)]
    group = {"records": len(selected), "extrema": {}}
    for field in fields:
        candidates = [row for row in selected if row.get(field)]
        if not candidates:
            continue
        row = max(candidates, key=lambda item: float(item[field]))
        best = {key: row[key] for key in ("source_line", "mode", "section", "fault", "pf_warning_count")}
        for column in ("branch", "breaker", "method", "phase", "bess_count", "branch_side", "terminal",
                       "fault_location", "scenario", "breaking_time_s", "contact_time_s", "final_interruption_assumed_s"):
            if row.get(column):
                best[column] = row[column]
        group["extrema"][field] = dict(best, value=float(row[field]))
    return group


def main():
    raw = json.loads((HERE / "duty_summary.json").read_text(encoding="utf-8"))
    logs = json.loads((HERE / "duty_comshc_log.json").read_text(encoding="utf-8"))
    terminal = read("branch_terminal_duties.csv")
    trace = read("branch_trace_duties.csv")
    pairs = read("abc_pf_model_comparison.csv")
    assert sha(PFD) == raw["source_pfd_sha256"]
    assert all(sha(CARDS / key) == value for key, value in raw["inputs_sha256"].items())
    assert len(logs) == len(terminal) + len(trace) // 3
    assert all(row["valid"] and not row["errors"] for row in logs)
    assert all(row["pf_valid"] == "True" for row in terminal + trace)
    assert not any(row["settings"]["iopt_brc"] for row in logs)
    terminal_metrics = ("ikss_ka", "ib_ka", "ib_worst_both_directions_ka", "ip_ka", "ith_ka",
                        "ith_worst_both_directions_ka", "branch_thermal_max_ka2s",
                        "branch_screening_dc_45ms_ka", "branch_screening_dc_60ms_ka")
    trace_metrics = ("ib_ka", "ib_screening_upper_ka", "idc_screening_45ms_ka", "idc_screening_60ms_ka",
                     "ith_screening_45ms_ka", "thermal_screening_45ms_ka2s")
    terminal_quality = lambda row: row["pf_warning_count"] == "0" and row["bess_count"] == "4"
    trace_quality = lambda row: terminal_quality(row) and row["original_trace_warnings"] == "0"
    summary = dict(
        source_pfd_sha256=raw["source_pfd_sha256"],
        prior_evidence_sha256=raw["inputs_sha256"],
        converged_pf_command_return=sum(row["code"] == 0 for row in logs),
        warning_counts=dict(Counter(warning_group(row["warnings"]) for row in logs)),
        warning_counts_terminal=dict(Counter(warning_group(row["warnings"]) for row in logs[:len(terminal)])),
        warning_counts_trace=dict(Counter(warning_group(row["warnings"]) for row in logs[len(terminal):])),
        terminal_nominal_methods=sorted({(r["mode"],r["section"],r["method"],r["pcs_limit_pu"],r["bess_count"]) for r in terminal}),
        trace_opening_scenarios=dict(Counter(row["scenario"] for row in trace[::6])),
        trace_prior_breaker_reconfigurations=sum(bool(row["earlier_open_breakers"]) for row in trace[::6]),
        trace_remote_phase_records=sum(row["natively_incident"] == "False" for row in trace),
        terminal_warning_free=group_stats(terminal, terminal_metrics, terminal_quality),
        terminal_all=group_stats(terminal, terminal_metrics, lambda row: True),
        trace_warning_free=group_stats(trace, trace_metrics, trace_quality),
        trace_all=group_stats(trace, trace_metrics, lambda row: True),
        cross_model_by_fault={
            fault: dict(records=len(group), warned=sum(r["pf_warning_count"] != "0" for r in group),
                        max_abs_delta_no_warning_ka=max((abs(float(r["signed_pf_minus_abc_ka"])) for r in group
                                                       if r["pf_warning_count"] == "0"), default=None))
            for fault in ("3PH","LL","LLG","LG")
            for group in ([r for r in pairs if r["fault"] == fault],)
        },
        files_sha256={name:sha(HERE / name) for name in ("branch_terminal_duties.csv", "branch_trace_duties.csv",
                      "duty_comshc_log.json", "abc_crosscheck.csv", "abc_pf_model_comparison.csv")},
    )
    with (HERE / "review.json").open("w", encoding="utf-8") as handle:
        json.dump(summary, handle, ensure_ascii=False, allow_nan=False, indent=2)
        handle.write("\n")
    metrics = ("ib_worst_both_directions_ka", "ip_ka", "ith_worst_both_directions_ka", "branch_thermal_max_ka2s")
    table = []
    for breaker in sorted({row["breaker"] for row in terminal}):
        for method in ("iec_max", "complete"):
            for state in ("grid", "island"):
                group = group_stats(terminal, metrics,
                                    lambda r: r["breaker"] == breaker and r["method"] == method
                                    and (r["mode"] == "M21") == (state == "island") and terminal_quality(r))
                if not group["records"]:
                    continue
                for key, fit in group["extrema"].items():
                    table.append(dict(fit, operating_state=state,
                                      warning_free_records=group["records"], metric=key))
    if table:
        with (HERE / "branch_device_summary.csv").open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(dict.fromkeys(key for row in table for key in row)))
            writer.writeheader()
            writer.writerows(table)
    print(json.dumps({key:summary[key] for key in ("warning_counts_terminal","warning_counts_trace",
                      "trace_opening_scenarios","trace_prior_breaker_reconfigurations","cross_model_by_fault")}, ensure_ascii=True))


if __name__ == "__main__":
    main()
