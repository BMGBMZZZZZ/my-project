"""Single-phase FX1 earth faults in the drawing-7 ES2-only island."""
import csv
import json
import math
import sys
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "scheme7"))
from study_s7 import SC, cases, samples, topology

sys.path.insert(0, str(ROOT / "scheme2"))
from grounding_review import modified_sequence


def write_rows(name, rows):
    with (HERE / name).open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def solve_fault(net, bus, rf):
    if rf == 0:
        return net.solve(bus, "1ph")
    zbase = net.kv[net.ix[bus]] ** 2 / SC.SB
    stamp = SC.fault_y012
    with patch.object(SC, "fault_y012", lambda kind: stamp(kind, zbase / rf)):
        return net.solve(bus, "1ph")


def main():
    args = next(c for c in cases() if c[:2] == ("drawing_5_2_7", "I01_ES2"))
    _, _, grid, _, ess, pv, motor, diesel, _ = args
    cfg, model, mode, live, _ = topology(*args)
    assert mode["PCC"] == 0 and mode["BC10"] == 1
    assert mode["GS10_1"] == 1 and mode["GS10_2"] == 0
    assert model.branch("FX1")["f"] == "F1" and model.branch("FX1")["t"] == "X1"
    assert all(b["f"] == "L1" for b in model.branches if b["role"].startswith("col_"))
    assert next(s for s in model.sources if s["kind"] == "grid")["bus"] == "L2"
    assert sum(b["f"] == "X1" or b["t"] == "X1" for b in model.branches) == 1
    neutral = json.loads((ROOT / "scheme2/remedy_verification.json").read_text(encoding="utf-8"))["B"]["neutral"]
    classes = {"coil": SC.SeqNet, "low_r": modified_sequence("B", neutral)}
    rows = []
    checks = []
    parameters = []
    for plan, cls in classes.items():
        for theta in samples(cfg, grid, ess, pv, motor, diesel):
            net = cls(model, mode, theta, False)
            assert set(net.buses) == live and [c["id"] for c in net.conv] == ["ESS2"]
            assert set(net.ground_info) == {"GS10_1"}
            parameters.append(dict(plan=plan, **theta, ic_before_replacement_A=net.ground_info["GS10_1"]["ic_a"]))
            for rf in (0, 100, 1000):
                for bus in sorted(live):
                    out = solve_fault(net, bus, rf)
                    assert out["ok"], (plan, theta["name"], bus, rf)
                    k = net.ix[bus]
                    currents, head = net.branch_current(out["V012"], "FX1", "f")
                    assert net.buses[head] == "F1"
                    residual = 3 * abs(currents[0]) * net.ibase[head] * 1000
                    fault_current = out["ik_ka"] * 1000
                    if rf:
                        v_a_volts = abs(sum(out["V012"][:, k])) * net.kv[k] * 1000 / math.sqrt(3)
                        assert math.isclose(v_a_volts / rf, fault_current, rel_tol=1e-8, abs_tol=1e-7)
                    assert math.isclose(out["i0x3_a"], fault_current, rel_tol=1e-8, abs_tol=1e-6)
                    rows.append(dict(grounding=plan, sample=theta["name"], rf_ohm=rf,
                                     fault_bus=bus, zone="internal_end" if bus == "X1" else "external",
                                     fx1_head_3i0_A=residual, fault_A=fault_current, iterations=net.last["iters"]))
    with (ROOT / "scheme7/relay_measurements.csv").open(encoding="utf-8-sig", newline="") as handle:
        archive = {(r["sample"], r["fault_bus"]): float(r["three_i0_A"]) for r in csv.DictReader(handle)
                   if (r["layout"], r["state"], r["fault_type"], r["relay"])
                   == ("drawing_5_2_7", "I01_ES2", "1ph", "FX1")}
    for row in rows:
        if row["grounding"] == "coil" and row["rf_ohm"] == 0:
            checks.append(abs(row["fx1_head_3i0_A"] - archive[row["sample"], row["fault_bus"]]))
    assert len(checks) == 4 * len(live) and max(checks) < 1e-7

    windows = []
    for plan in classes:
        by_plan = [r for r in rows if r["grounding"] == plan]
        external = [r for r in by_plan if r["zone"] == "external"]
        worst = max(external, key=lambda r: r["fx1_head_3i0_A"])
        bolted = max((r for r in external if r["rf_ohm"] == 0), key=lambda r: r["fx1_head_3i0_A"])
        lower = cfg["protection"]["k_rel_0"] * worst["fx1_head_3i0_A"]
        for rf in (0, 100, 1000):
            ends = [r for r in by_plan if r["zone"] == "internal_end" and r["rf_ohm"] == rf]
            minimum = min(ends, key=lambda r: r["fx1_head_3i0_A"])
            upper = minimum["fx1_head_3i0_A"] / cfg["protection"]["k_sen_0"]
            windows.append(dict(grounding=plan, rf_ohm=rf, end_ct_min_A=minimum["fx1_head_3i0_A"],
                                end_ct_max_A=max(r["fx1_head_3i0_A"] for r in ends),
                                end_fault_min_A=min(r["fault_A"] for r in ends),
                                end_fault_max_A=max(r["fault_A"] for r in ends),
                                min_sample=minimum["sample"], max_external_ct_A=worst["fx1_head_3i0_A"],
                                external_bolted_max_A=bolted["fx1_head_3i0_A"], external_rf_ohm=worst["rf_ohm"],
                                external_location=worst["fault_bus"], external_sample=worst["sample"],
                                lower_A=lower, upper_A=upper, feasible=lower <= upper))
    write_rows("all_faults.csv", rows)
    write_rows("windows.csv", windows)
    audit = dict(state=args[1], topology=args[0], switches=mode, live=sorted(live), sources=["ESS2"],
                 ct="FX1 from F1 to X1", neutral=neutral["GS10_1"], samples=parameters,
                 k_rel_0=cfg["protection"]["k_rel_0"], k_sen_0=cfg["protection"]["k_sen_0"],
                 attempts=len(rows), converged=len(rows), bolted_replay_count=len(checks),
                 max_bolted_difference_A=max(checks), ohm_law_validated=sum(r["rf_ohm"] > 0 for r in rows))
    (HERE / "verification.json").write_text(json.dumps(audit, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"{len(rows)} cases, {len(checks)} bolted replay checks; maximum difference {max(checks):.3g} A")


if __name__ == "__main__":
    main()
