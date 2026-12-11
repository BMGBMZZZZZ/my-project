"""Apply engineering bounds to the native T4 fault waveforms."""

import json
from pathlib import Path
import statistics
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from native_support import read_csv, settling, write_csv, write_json

PCS = ("BESS_A", "BESS_B", "BESS_C", "BESS_D")
I_BASE_KA = 25.2 / (3 ** 0.5 * 0.69)


def main():
    source = HERE.parent / "system_rms"
    output = []
    for path in sorted(source.glob("grid_fault_*.json")):
        native = json.loads(path.read_text(encoding="utf-8"))
        if "error" in native:
            output.append({"case": path.stem, "native_complete": False, "error": native["error"]})
            continue
        signals = read_csv(path.with_suffix(".csv"))
        rows = [{key: float(number) for key, number in r.items()} for r in signals]
        start, stop = native["fault"]["on_s"], native["fault"]["off_s"]
        fault = [r for r in rows if start + 0.04 <= r["time_s"] <= stop - 0.02]
        post = [r for r in rows if r["time_s"] > stop + 0.02]
        voltages = [field for field in rows[0] if field.startswith("BUS_") and field.endswith("_u_pu")]
        frequency = [name + "_frequency_hz" for name in PCS]
        tail = [r for r in post if r["time_s"] >= post[-1]["time_s"] - 0.5]
        result = {
            "case": path.stem, "native_complete": True, "error": "",
            "fault_time_s": stop - start,
            "min_pcs_residual_pu": min(r[name + "_u_pu"] for name in PCS for r in fault),
            "median_pcs_fault_current_pu": statistics.median(
                r[name + "_current_ka"] / I_BASE_KA for name in PCS for r in fault),
            "max_post_clear_station_voltage_pu": max(r[key] for key in voltages for r in post),
            "max_post_clear_pcs_current_pu": max(r[name + "_current_ka"] / I_BASE_KA for name in PCS for r in post),
            "max_tail_pcs_active_pu": max(abs(r[name + "_p_mw"]) / 25.2 for name in PCS for r in tail),
            "station_frequency_and_voltage_recovery_s": settling(
                rows, stop, lambda r: all(0.9 <= r[v] <= 1.1 for v in voltages)
                and all(abs(r[f] - 50) <= 0.5 for f in frequency)
            ),
            "trip": max(int(r[name + "_trip"] > 0.5) for name in PCS for r in rows),
        }
        dsl = all(f"{name}_io_r_dsl" in rows[0] for name in PCS)
        if dsl:
            result["max_post_clear_dsl_current_request_pu"] = max(
                (r[name + "_io_r_dsl"] ** 2 + r[name + "_io_i_dsl"] ** 2) ** 0.5
                for name in PCS for r in post)
        output.append(result)
    names = sorted({key for r in output for key in r})
    write_csv(HERE / "system_fault_review.csv", [{k: row.get(k, "") for k in names} for row in output])
    write_json(HERE / "system_fault_review.json", {"scope": "native T4-M21 study faults", "cases": output})
    print(f"Reviewed {len(output)} native T4 fault cases against voltage, current and frequency limits.")


if __name__ == "__main__":
    main()
