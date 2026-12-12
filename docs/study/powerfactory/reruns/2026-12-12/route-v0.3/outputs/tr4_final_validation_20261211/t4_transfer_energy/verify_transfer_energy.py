"""Recheck T4 H7674/H7675 with the candidate critical-load transfer and one BESS out."""
import csv
import json
import os
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUTPUTS = ROOT / "outputs"
TRANSFER = OUTPUTS / "tr4_remaining_20261211/t4_transfer"
SUPPLY = OUTPUTS / "tr4_full_closure_20261211/supply"
DISPATCH = OUTPUTS / "tr4_t4_20261210_094015/ci_inputs_20261210/sections/projects/tr4/source/delivery/p_curves.csv"
sys.path.insert(0, str(TRANSFER))
from transfer import (
    BESS, BUS, EVENTS, FILES, HANDOVER, LENGTHS, LOADS, PF, PV, REPLAY, SIDES, Context,
    ControlledState, Interface, Transfer, activate, engine, live, measurement,
    native_solver, prepared, profiles, put, read, scenario_data, sha,
)

HOURS = (7674, 7675)
MODE = "T4-M21"
OFFLINE = ("none", *BESS)


def prepare_combined(state, mode, demand, fault, unavailable):
    bus_event = EVENTS[fault]
    key = (MODE, bus_event)
    original = state.actions[key]
    if unavailable != "none":
        collector = state.actions[MODE, "SUP_OUT_LINE_" + unavailable]
        reference = collector[0]["references_after"]
        state.actions[key] = [
            dict(action, step=str(step), references_after=reference)
            for step, action in enumerate([*original, *collector], 1)
        ]
    try:
        return prepared(state, mode, demand, bus_event)
    finally:
        state.actions[key] = original


def run_pf(app, pf, state, mode, profile_rows, issues):
    model = Transfer(state)
    for hour, demand in profile_rows.items():
        for fault in SIDES:
            for distance in LENGTHS:
                for unavailable in OFFLINE:
                    key = dict(hour=hour, fault_side=fault, length_km=distance, unavailable=unavailable)
                    row = dict(demand)
                    active = tuple(unit for unit in BESS if unit != unavailable)
                    scheduled_mw = sum(-row[name + "_p_mw"] for names in LOADS.values() for name in names)
                    for unit in BESS:
                        row[unit + "_p_mw"] = scheduled_mw / len(active) if unit in active else 0.0
                    app.ResetCalculation()
                    state_info = prepare_combined(state, mode, row, fault, unavailable)
                    model.local(fault)
                    model.cable.dline = distance
                    solve, _ = native_solver(state, pf, issues, key)
                    record = dict(**key, status="未通过", reference=state_info["references"],
                                  expected_units=list(active), scheduled_mw=scheduled_mw)
                    if not solve("fault isolated, tie open") or not model.permit(fault):
                        record["failure"] = "初始潮流或先分后合许可未通过"
                        yield record
                        continue
                    model.connect(fault)
                    if not solve("critical load boards transferred"):
                        record["failure"] = "转供后潮流无有效解"
                        yield record
                        continue
                    measured = measurement(model, row, fault, False, None)
                    quantities = measured.pop("readback")
                    online = tuple(unit for unit in BESS if live(state.o[unit]))
                    powers = {unit: quantities[unit + "_p_mw"] for unit in online}
                    collected = unavailable == "none" or bool(state.o["LINE_" + unavailable].outserv)
                    checks = measured["checks"] | dict(
                        online_source_identity=online == active,
                        requested_collector_disconnection=collected,
                        no_pv_diesel=all(abs(state.o[name].GetAttribute("pgini")) <= 1e-9 for name in PV)
                            and abs(quantities["diesel_total_p_mw"]) <= 1e-9,
                        all_branches_within_continuous_nameplate=not quantities["branches_above_nameplate"],
                        bess_output_meets_scheduled_demand=sum(powers.values()) >= scheduled_mw - .01
                            and all(p >= 0.0 for p in powers.values()),
                        dead_faulted_bus=not live(state.o[BUS[fault]]),
                    )
                    record.update(measured, checks=checks, active_units=online, pcs_p_mw=powers,
                                  pcs_q_mvar={unit: quantities[unit + "_q_mvar"] for unit in online},
                                  max_pcs_s_mva=quantities["bess_max_s_mva"],
                                  max_branch_loading_pct=quantities["max_branch_load_pct"],
                                  status="通过" if all(checks.values()) else "未通过")
                    yield record


def energy_summaries(records, setup, start_soc):
    capacity = setup["capacities_mwh_bol"] / len(BESS)
    soh, efficiency = setup["soh_assumption"], setup["efficiency_assumption"]
    floor = setup["conservative_floor"]
    available_dc = (start_soc - floor) * soh * capacity
    result = []
    for key in dict.fromkeys((r["fault_side"], r["length_km"], r["unavailable"]) for r in records):
        rows = [r for r in records if key == (r["fault_side"], r["length_km"], r["unavailable"])]
        row = dict(zip(("fault_side", "length_km", "unavailable"), key))
        if tuple(r["hour"] for r in rows) != HOURS or any(r["status"] != "通过" for r in rows):
            result.append(dict(**row, result="潮流证据不足"))
            continue
        ac = {unit: sum(r["pcs_p_mw"][unit] for r in rows) for unit in rows[0]["active_units"]}
        dc = {unit: power / efficiency for unit, power in ac.items()}
        endpoint = {unit: start_soc - e / (soh * capacity) for unit, e in dc.items()}
        minimum_soc = min(endpoint.values())
        critical = sum(r["scheduled_mw"] for r in rows)
        result.append(dict(**row, result="通过" if minimum_soc >= floor else "电量不足",
                           online_units=len(ac), critical_load_mwh=critical, bess_output_ac_mwh=sum(ac.values()),
                           network_loss_ac_mwh=sum(ac.values()) - critical, required_dc_mwh=sum(dc.values()),
                           minimum_end_soc=minimum_soc, worst_unit=min(endpoint, key=endpoint.get),
                           min_start_soc_at_floor=floor+max(dc.values())/(soh*capacity),
                           min_unit_BOL_capacity_at_floor_mwh=max(dc.values())/(soh*(start_soc-floor)),
                           total_dc_energy_margin_mwh=sum(available_dc-e for e in dc.values()),
                           even_sharing_aux_power_ac_ceiling_mw=len(dc)*min(available_dc-e for e in dc.values())*efficiency/len(HOURS),
                           min_board_pu=min(min(r["voltages"].values()) for r in rows),
                           max_tie_current_a=max(max(r["cable"][x] for x in ("i1_a", "i2_a")) for r in rows),
                           max_normal_current_a=max(max(r["normal_incomers_a"].values()) for r in rows),
                           max_pcs_mva=max(r["max_pcs_s_mva"] for r in rows)))
    return result


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    assumptions = SUPPLY / "h7674_energy_assumptions.json"
    files = (*FILES, REPLAY, DISPATCH, assumptions, SUPPLY / "h7674_2h_limits.csv",
             TRANSFER / "transfer_readback.json", *(HANDOVER / "build" / (k + ".csv")
             for k in ("line", "switch", "transformer", "motor", "load", "static_generator")))
    original_hash = {str(file.relative_to(ROOT)): sha(file) for file in files}
    supply = json.loads(assumptions.read_text(encoding="utf-8"))
    soc_rows = read(DISPATCH)
    starting = [float(soc_rows[i]["Y0001__SOC"]) for i in (HOURS[0]-1, HOURS[0])]
    base_soc = min(starting)
    assert starting == supply["soc_prefault_from_dispatch"] and base_soc > supply["conservative_floor"]
    profile_rows, _ = profiles()
    selected = {row["hour"]: row for mode, row in scenario_data(profile_rows, FILES[2]) if mode == MODE}
    assert tuple(selected) == HOURS
    with os.add_dll_directory(str(PF)), (HERE / "native_issues.jsonl").open("w", encoding="utf-8") as issues:
        os.environ["PATH"] = str(PF) + os.pathsep + os.environ["PATH"]
        workspace_dir = ROOT / "tmp/tr4_final_transfer_pf"
        workspace_dir.mkdir(exist_ok=True)
        workspace = Path(tempfile.mkdtemp(dir=workspace_dir, prefix="transfer_energy_")).resolve()
        app, pf = engine(workspace)
        project, _ = activate(app)
        ctx = Context("pkg3", Interface(REPLAY), app)
        model = ControlledState(ctx)
        mode, = (row for row in ctx.read("modes.csv") if row["mode_id"] == MODE)
        records = []
        for entry in run_pf(app, pf, model, mode, selected, issues):
            records.append(entry)
            print(*(entry[k] for k in ("hour", "fault_side", "length_km", "unavailable", "status")), flush=True)
            put(HERE / "pf_hourly_readback.json", records)
        model.close()
        project.Deactivate()
    assert all(sha(ROOT / path) == digest for path, digest in original_hash.items())
    results = energy_summaries(records, supply, base_soc)
    fields = list(dict.fromkeys(k for row in results for k in row))
    with (HERE / "two_hour_energy.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(results)
    assert len(records) == len(HOURS)*len(SIDES)*len(LENGTHS)*len(OFFLINE)
    assert len(results) == len(SIDES)*len(LENGTHS)*len(OFFLINE)
    put(HERE / "verification.json", dict(
        source_files_sha256=original_hash, unchanged=True, source_mode=MODE, hours=list(HOURS),
        passed_pf=sum(r["status"] == "通过" for r in records), total_pf=len(records),
        passed_energy=sum(r["result"] == "通过" for r in results), total_energy=len(results),
        starting_soc_source=starting, starting_soc=base_soc, basis=supply,
    ))


if __name__ == "__main__":
    main()
