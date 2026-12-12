"""Native point check of PCC import after isolating either 10 kV bus."""
import json
import math
import os
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from step5_native import (
    BESS, CAPS, Context, ControlledState, F, FILES, GRID, Interface, PF, REPLAY,
    ROOT, Stream, TAN, activate, engine, fixed_control, measure, native_solver,
    numeric, prepared, profiles, put, read, sha, share, write,
)

YEARS = ("Y0001", "Y0010")
EVENTS = ("BUSFAULT_BUS_LOAD_10_I", "BUSFAULT_BUS_LOAD_10_II")
HOURS = (4302, 4303, 4304)
P_TARGET = 0.50
Q_TARGET = 0.10
PV = tuple(f"PV_{suffix}" for suffix in "ABCD")


def live(obj):
    return not obj.outserv and bool(obj.IsEnergized())


def pcc(obj):
    return (numeric(obj, "m:P:bus1"), numeric(obj, "m:Q:bus1"))


def grid_limits(state, bess):
    out = {}
    for name, obj in bess.items():
        row = state.rows["static_generator"][name]
        rated = float(row["sn_mva"])
        make = math.sqrt(max(0, rated**2 - numeric(obj, "pgini")**2))
        out[name] = min(make, float(row["q_max_mvar"]))
    return out


def run_case(state, row, mode, event, solve):
    info = prepared(state, mode, row, event)
    assert info["topology_allowed"]
    assert solve("baseline_native_controls")
    baseline = measure(state, row, False, GRID, heavy=True)
    lost = [name for kind in ("load", "motor") for name in state.ids[kind]
            if not live(state.o[name])]
    outaged_bus = event.removeprefix("BUSFAULT_")
    assert not live(state.o[outaged_bus]) and baseline["dead_main"] == 1

    seed = {name: int(state.o[name].ncapa) for name in CAPS if live(state.o[name])}
    caps, bess, grids = fixed_control(state, GRID, seed)
    assert len(grids) == 1
    grid = grids[0]
    pv = {name: state.o[name] for name in PV if live(state.o[name])}
    assets = {**bess, **pv}
    initial_p = {name: numeric(obj, "pgini") for name, obj in assets.items()}
    bess_room = {name: max(0, initial_p[name]) for name in bess}
    pv_room = {name: max(0, initial_p[name]) for name in pv}
    removed_caps = []

    def set_active(reduction):
        stop_bess = min(reduction, sum(bess_room.values()))
        stop_pv = min(reduction - stop_bess, sum(pv_room.values()))
        changed = {**share(stop_bess, bess_room), **share(stop_pv, pv_room)}
        for name, obj in assets.items():
            val = initial_p[name] - changed[name]
            record = state.rows["static_generator"][name]
            assert float(record["p_min_mw"]) - 1e-6 <= val <= float(record["p_max_mw"]) + 1e-6
            write(obj, F["generator_active_setpoint"], val)
        for name, obj in bess.items():
            write(obj, "q_max", grid_limits(state, bess)[name] / float(state.rows["static_generator"][name]["sn_mva"]))
        return changed

    assert solve("fixed_controls_zero_bess_q")
    reduction = 0.
    q_total = 0.
    max_reduction = sum(bess_room.values()) + sum(pv_room.values())
    for _ in range(20):
        p, q = pcc(grid)
        if q < Q_TARGET - .002:
            if q_total > 1e-9:
                q_total = max(q_total + q - Q_TARGET, 0.)
            else:
                # Per D4, withdraw the highest-voltage online bank first.
                on_caps = [name for name, obj in caps.items() if obj.ncapa]
                if on_caps:
                    name = max(on_caps, key=lambda k: (numeric(state.o[state.rows["shunt"][k]["bus"]], "m:u"), k))
                    write(caps[name], "ncapa", 0)
                    removed_caps.append(name)
        elif abs(q - Q_TARGET) > .002:
            q_total += q - Q_TARGET

        if abs(p - P_TARGET) < .002 and abs(q - Q_TARGET) < .002:
            break
        reduction = min(max(reduction + P_TARGET - p, 0.), max_reduction)
        changed = set_active(reduction)
        q_limits = grid_limits(state, bess)
        q_total = min(q_total, sum(q_limits.values()))
        for name, value in share(q_total, q_limits).items():
            write(bess[name], "qgini", value)
        assert solve("control_trial")

    result = measure(state, row, False, GRID, heavy=True)
    after_lost = [name for kind in ("load", "motor") for name in state.ids[kind]
                  if not live(state.o[name])]
    result_p, result_q = pcc(grid)
    asset_readback = {}
    for name, obj in assets.items():
        actual_p, actual_q = pcc(obj)
        data = state.rows["static_generator"][name]
        asset_readback[name] = dict(p_base_mw=initial_p[name], p_mw=actual_p, q_mvar=actual_q,
                                    sn_mva=float(data["sn_mva"]),
                                    s_mva=math.hypot(actual_p, actual_q))
    within_limits = all(
        float(state.rows["static_generator"][name]["p_min_mw"]) - 1e-4 <= asset["p_mw"]
        <= float(state.rows["static_generator"][name]["p_max_mw"]) + 1e-4
        and asset["s_mva"] <= asset["sn_mva"] + 1e-4
        and -1e-4 <= asset["q_mvar"] <= float(state.rows["static_generator"][name]["q_max_mvar"]) + 1e-4
        for name, asset in asset_readback.items()
    )
    checks = dict(native_valid=True, topology_unchanged=after_lost == lost and not live(state.o[outaged_bus])
                  and result["dead_main"] == baseline["dead_main"] and result["pcc_ids"] == baseline["pcc_ids"],
                  import_p=result_p > 0, import_q=result_q > 0, pcc_pf_ok=result_q <= TAN * result_p,
                  voltage_branch_ok=(not result["low_main_count"] and not result["high_main_count"]
                                     and not result["overloaded_branches"]),
                  asset_limits_ok=within_limits, target_achieved=abs(result_p - P_TARGET) < .002
                  and abs(result_q - Q_TARGET) < .002)
    return (baseline, result, lost, seed, removed_caps, asset_readback, checks)


def main():
    fingerprints = {str(path.relative_to(ROOT)): sha(path) for path in FILES}
    original = {}
    for year in YEARS:
        for event in EVENTS:
            path = HERE.parent / "n1_batched" / f"{year}_{event}_2190_4379.csv"
            fingerprints[str(path.relative_to(ROOT))] = sha(path)
            original[year, event] = {int(item["hour"]): item for item in read(path) if int(item["hour"]) in HOURS}
            assert set(original[year, event]) == set(HOURS)
    source_rows, _ = profiles()
    rows = []
    details = []
    with os.add_dll_directory(str(PF)):
        os.environ["PATH"] = str(PF) + os.pathsep + os.environ["PATH"]
        app, pf = engine(Path(tempfile.mkdtemp(prefix="TR4_Step5_reverse_")).resolve())
        activate(app)
        ctx = Context("pkg3", Interface(REPLAY), app)
        mode = next(item for item in ctx.read("modes.csv") if item["mode_id"] == "T4-M19")
        with (HERE / "native_issues.jsonl").open("w", encoding="utf-8") as issue:
            for year in YEARS:
                for event in EVENTS:
                    for hour in HOURS:
                        row = source_rows[year][hour]
                        ident = dict(series=year, event=event, hour=hour, timestamp=row["timestamp"])
                        state = ControlledState(ctx)
                        try:
                            solve, calls = native_solver(state, pf, issue, ident)
                            a, b, lost, caps, removed, assets, checks = run_case(state, row, mode, event, solve)
                            reference = original[year, event][hour]
                            rows.append(dict(**ident, **checks, native_calls=len(calls),
                                             qds_p_mw=reference["pcc_p_mw"], qds_q_mvar=reference["pcc_q_mvar"],
                                             baseline_p_mw=a["pcc_p_mw"], baseline_q_mvar=a["pcc_q_mvar"],
                                             pcc_p_mw=b["pcc_p_mw"], pcc_q_mvar=b["pcc_q_mvar"],
                                             pcc_pf=b["pcc_p_mw"] / math.hypot(b["pcc_p_mw"], b["pcc_q_mvar"]),
                                             pv_cut_mw=sum(x["p_base_mw"] - x["p_mw"] for n, x in assets.items() if n in PV),
                                             bess_p_reduction_mw=sum(x["p_base_mw"] - x["p_mw"] for n, x in assets.items() if n in BESS),
                                             bess_q_mvar=b["bess_total_q_mvar"], min_main_pu=b["min_main_pu"],
                                             max_main_pu=b["max_main_pu"], max_branch_pct=b["max_branch_load_pct"],
                                             lost_mw=b["unsupplied_load_mw"], lost_loads=" ".join(lost),
                                             removed_caps=" ".join(removed)))
                            details.append(dict(**ident, baseline=a, dispatched=b, baseline_caps=caps,
                                                removed_caps=removed, assets=assets, checks=checks, source_soc=row["source_soc"]))
                            print(ident, rows[-1]["pcc_p_mw"], rows[-1]["pcc_q_mvar"], checks, flush=True)
                        finally:
                            state.close()
    assert all(sha(ROOT / path) == digest for path, digest in fingerprints.items())
    put(HERE / "details.json", dict(input_sha256=fingerprints, active_target_mw=P_TARGET,
                                    reactive_target_mvar=Q_TARGET, cases=details))
    results = HERE / "results.csv"
    with results.open("w", encoding="utf-8-sig", newline="") as f:
        import csv
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    assert len(rows) == len(YEARS) * len(EVENTS) * len(HOURS)
    assert all(all(item["checks"].values()) for item in details), "See per-case checks for incomplete points."


if __name__ == "__main__":
    main()
