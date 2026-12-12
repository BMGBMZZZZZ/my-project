"""Verify matched H7674 evidence and render the review figure."""
from hashlib import sha256
from pathlib import Path
from collections import Counter
import csv
import json
import math


HERE = Path(__file__).resolve().parent
CRITICAL = ("LOAD_I_IMPORTANT", "MOTOR_I", "LOAD_II_IMPORTANT", "MOTOR_II")
GENERAL = ("LOAD_I_GENERAL", "LOAD_II_GENERAL")
COLORS = ("#177E89", "#CB5A29", "#3A557D")


def read_json(name):
    return json.loads((HERE / name).read_text(encoding="utf-8-sig"))


def read_csv(name):
    with (HERE / name).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def transients():
    tags = (
        ("B1_four", "4 BESS, all loads"),
        ("B1_three", "3 BESS, all loads"),
        ("B1_three_critical", "3 BESS, general load shed"),
    )
    result = []
    for tag, caption in tags:
        name = f"h7674_dynamic_{tag}"
        log = read_json(f"{name}.json")
        wave = read_csv(f"{name}.csv")
        units = log["expected_units_in_service"]
        time = [float(r["time_s"]) for r in wave]
        frequency = [min(float(r[f"{u}_frequency_hz"]) for u in units) for r in wave]
        monitor_load = [sum(float(r[f"{n}_P_mw"]) for n in CRITICAL) for r in wave]
        individual_min = {
            name: min(float(r[f"{name}_P_mw"]) for r, t in zip(wave, time) if t >= .5)
            for name in CRITICAL
        }
        general = [sum(abs(float(r[f"{name}_P_mw"])) for name in GENERAL) for r in wave]
        assert time[-1] == 8.0 and log["hour"] == 7674 and log["first_seconds_screen"]
        assert not log["quality_warning_messages"] and all(val > 0 for val in individual_min.values())
        assert all(log["pcs_trip"][x] == 0 for x in units)
        assert abs(log["pcc_after_final_mw"]) < .001
        cutoff = None
        if tag.endswith("critical"):
            cutoff = min(t for t, g in zip(time, general) if t >= .55 and g <= .001)
            assert general[-1] < .001 and abs(cutoff - .55) <= 2 * log["step_s"]
        else:
            assert general[-1] > 10
        measure = dict(
            tag=tag, final_frequency_hz=frequency[-1], min_frequency_hz=min(frequency),
            minimum_critical_p_from_open_mw=individual_min, general_load_current_window_end_mw=general[-1],
            first_time_general_total_below_1kw_s=cutoff,
        )
        result.append((caption, time, frequency, monitor_load, measure))
    assert result[2][4]["min_frequency_hz"] > result[1][4]["min_frequency_hz"]
    return result


def energy():
    snapshots = read_json("h7674_pf_static.json")
    totals = {row["case"]: row for row in read_csv("h7674_2h_limits.csv")}
    units = read_csv("h7674_2h_units.csv")
    assert len(snapshots) == 20 and len(totals) == 10 and len(units) == 32
    assert all(row["solved"] and row["gate"] for row in snapshots)
    for row in snapshots:
        assert row["pcc_closed"] == [0, 0]
        assert all(row["loads"][k]["p_mw"] > 0 for k in CRITICAL)
        if row["case"].startswith("critical"):
            assert all(not row["loads"][k]["switch_closed"] for k in GENERAL)
    for key, report in totals.items():
        matching = [u for u in units if u["case"] == key]
        assert len(matching) == int(report["active_units"])
        assert math.isclose(sum(float(r["dc_energy_need_mwh"]) for r in matching),
                            float(report["measured_dc_need_mwh"]), rel_tol=1e-12)
        assert math.isclose(min(float(r["soc_end"]) for r in matching),
                            float(report["measured_worst_soc_at_120_min"]), rel_tol=1e-12)
        assert float(report["measured_worst_soc_at_120_min"]) >= .10
    return dict(
        original_pf_snapshots=len(snapshots), post_island_cases=len(totals),
        worst_all_load_soc_at_2h=min(float(u["soc_end"]) for u in units if u["case"].startswith("all")),
        worst_critical_soc_at_2h=min(float(u["soc_end"]) for u in units if u["case"].startswith("critical")),
    )


def s7():
    matrix = read_csv("s7_coverage.csv")
    rows = read_csv("s7_step_refinement.csv")
    log = read_json("retry_s7/model.json")
    assert len(matrix) == 126 and len(rows) == log["completed"] == 22 and log["source_unchanged"]
    invalid = {r["parent_case"] for r in rows if r["original_quality"] != "有效"}
    recovered = Counter(
        r["parent_case"] for r in rows if r["parent_case"] in invalid and r["gate"] == "符合原 E4 故障判据"
    )
    assert len(invalid) == 8 and len(recovered) == 2 and set(recovered.values()) == {2}
    assert all(r["vfd_interruption"] == "True" for r in rows if r["parent_case"] in recovered)
    return dict(coverage_rows=len(matrix), refinements=len(rows), previously_indeterminate=len(invalid),
                confirmed_two_steps=list(recovered), original_archive_pfd_sha256=log["source_pfd_sha256"])


def native_extension():
    data = read_json("s7_native_extension/summary.json")
    assert data["source_unchanged"]
    cases = {r["case"]: r for r in data["cases"]}
    assert len(cases) == 9 and all("error" not in r for r in cases.values())
    opening = cases["X1_3ph_11_all"]["observed_open_s"]
    assert cases["X1_3ph_11_all"]["quality"] == "有效"
    assert abs(opening["FX1"] - .2695) < .001 and all(
        value is None for name, value in opening.items() if name != "FX1"
    )
    assert cases["F2_3ph_11_LF2"]["observed_open_s"]["BC10"] is not None
    assert cases["F2_3ph_11_LF2"]["quality"] == "不足"
    assert cases["F2_1phg_11_all"]["verified_grounded_phase_count"] == 1
    assert all(cases[f"F2_2phg_11_{mode}"]["verified_grounded_phase_count"] == 2 for mode in ("all", "LF2"))
    fine = read_json("s7_native_fine/summary.json")
    assert fine["source_unchanged"] and fine["source_pfd_sha256"] == data["source_pfd_sha256"]
    assert len(fine["cases"]) == 5 and all("error" not in r for r in fine["cases"])
    assert [r["quality"] for r in fine["cases"]] == ["有效", "有效", "不足", "不足", "不足"]
    return {
        "fine_provenance_sha256": sha256((HERE / "s7_native_fine/summary.json").read_bytes()).hexdigest(),
        "source_pfd_sha256": data["source_pfd_sha256"],
        "cases": [{key: row[key] for key in (
            "case", "quality", "end_s", "numerical_warnings", "observed_open_s",
        )} for row in cases.values()],
        "provenance_sha256": sha256((HERE / "s7_native_extension/summary.json").read_bytes()).hexdigest(),
    }


def plot(traces):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(9.2, 5.8), sharex=True, layout="constrained")
    for col, (caption, time, frequency, load, _) in zip(COLORS, traces):
        ax1.plot(time, frequency, label=caption, color=col, linewidth=1.8)
        ax2.plot(time, load, color=col, linewidth=1.8)
    for ax in (ax1, ax2):
        ax.axvspan(.50, .55, alpha=.22, color="#8394a2")
        ax.grid(alpha=.22, linewidth=.6)
        ax.spines[["top", "right"]].set_visible(False)
        ax.set_xlim(.2, 3.5)
    ax1.legend(loc="upper right", frameon=False)
    ax1.set_ylabel("Lowest online PCS frequency (Hz)")
    ax1.set_title("T4 H7674 unplanned island in PowerFactory")
    ax2.set_ylabel("Four critical load models (MW)")
    ax2.set_xlabel("Time in RMS simulation (s)")
    fig.savefig(HERE / "h7674_continuity.png", dpi=170)
    plt.close(fig)


def main():
    traces = transients()
    check = dict(
        h7674_energy=energy(), h7674_transients=[r[4] for r in traces], s7=s7(), s7_native_extension=native_extension(),
        sha256={file.name: sha256(file.read_bytes()).hexdigest() for file in HERE.iterdir()
                if file.suffix in {".csv", ".json"} and file.name.lower() != "verification.json"},
    )
    (HERE / "verification.json").write_text(json.dumps(check, indent=2, ensure_ascii=False), encoding="utf-8")
    plot(traces)
    print("Validated T4 energy, three RMS cases and S7 comparisons")


if __name__ == "__main__":
    main()
