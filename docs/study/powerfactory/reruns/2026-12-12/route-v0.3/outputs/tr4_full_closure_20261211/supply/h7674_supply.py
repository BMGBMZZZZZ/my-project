"""T4 same-window PowerFactory continuity evidence: transients and two-hour energy."""
from argparse import ArgumentParser
from hashlib import sha256
import math
import os
from pathlib import Path
import sys
import tempfile
import traceback

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
MOD = ROOT / "outputs/tr4_v03_20261211/t4_module_cards"
ARCHIVE = ROOT / "outputs/tr4_archive/TR4-PF-v0.11-2026-12-11/docs/study/powerfactory/reruns"
RMS_PATH = ARCHIVE / "2026-12-11/route-v0.11-followup/system_rms"
SECTIONS = ROOT / "outputs/tr4_t4_20261210_094015/ci_inputs_20261210/sections/projects/tr4"
sys.path[:0] = [str(MOD), str(RMS_PATH)]
from scan import activate, engine, PF, SOURCE, SCRIPTS, INTERFACE, table, write_table, save
import run_t4 as rms
import native_support as ns

sys.path.insert(0, str(SCRIPTS))
from controlled_state import ControlledState
from pf_common import Context, Interface

HOUR = 7674
FAULT_TIME = .5
FLOOR_PU = .90
EFF = .95
SOH = .80
CAP_MWH = 100.
LOADS = ("LOAD_I_IMPORTANT", "MOTOR_I", "LOAD_II_IMPORTANT", "MOTOR_II",
         "LOAD_I_GENERAL", "LOAD_II_GENERAL")
CRITICAL = LOADS[:4]
PCS = tuple(rms.PCS)
CAPS = tuple(rms.CAPS)

def sha(path):
    with path.open("rb") as f:
        return sha256(f.read()).hexdigest()

def get(o, attr, default=None):
    try:
        value = o.GetAttribute(attr)
        return default if isinstance(value, float) and not math.isfinite(value) else value
    except (AttributeError, RuntimeError):
        return default

def setup(app):
    project, _ = activate(app)
    context = Context("pkg2", Interface(INTERFACE), app)
    state = ControlledState(context)
    mode = {d["mode_id"]: d for d in context.read("modes.csv")}
    raw = context.read("hourly/element_p_y0001.csv")
    demand = {
        h: {**raw[h], "section_id": f"Y0001_H{h:04}"}
        for h in (HOUR, HOUR + 1)
    }
    assert set(d["mode_id"] for d in demand.values()) == {"T4-M19"}
    assert all(float(d[name + "_p_mw"]) == 0.0 for d in demand.values() for name in (
        "PV_A", "PV_B", "PV_C", "PV_D", "GEN_A", "GEN_B"))
    return project, context, state, mode, demand

def state_row(state, case, hour, requested, scenario, solved, log):
    if not solved:
        return dict(case=case, hour=hour, scenario=scenario, solved=False, log=log)
    snapshot = state.snapshot()
    power = {k: snapshot["source"].get(k) for k in PCS}
    critical = {
        n: dict(term=state.o[n].bus1.GetParent().loc_name,
                energized=bool(state.o[n].IsEnergized()),
                element_out_of_service=bool(state.o[n].outserv),
                switch_closed=bool(state.o["SW_" + n].on_off),
                p_mw=get(state.o[n], "m:P:bus1"),
                q_mvar=get(state.o[n], "m:Q:bus1"))
        for n in LOADS
    }
    voltage = {name: snapshot["bus"][name] for name in rms.SITES}
    report = dict(case=case, hour=hour, scenario=scenario, solved=True, log=log,
                  pcc_closed=[int(state.o["SW_PCC_" + k + "_35"].on_off) for k in ("MINE", "NEW")],
                  sources=power, loads=critical, min_site_u=min(voltage.values()),
                  max_site_u=max(voltage.values()), max_branch_loading=max(
                      v for v in snapshot["branch"].values() if v is not None
                  ), voltages=voltage,
                  caps=snapshot["shunts"], taps=snapshot["taps"], requested_mw=requested)
    vals = [v for v in power.values() if v is not None]
    report.update(total_pcs_mw=sum(v[0] for v in vals), max_pcs_mva=max(math.hypot(*v) for v in vals),
                  loss_mw=snapshot.get("loss_mw"),
                  critical_nominal_mw=sum(requested[n] for n in CRITICAL),
                  critical_served_mw=sum(critical[n]["p_mw"] or 0.0 for n in CRITICAL))
    report["gate"] = (
        all(critical[n]["energized"] and critical[n]["switch_closed"] and critical[n]["p_mw"] is not None
            and critical[n]["p_mw"] > 0 for n in CRITICAL)
        and FLOOR_PU <= report["min_site_u"] <= report["max_site_u"] <= 1.1
        and report["max_pcs_mva"] <= 25.2 and report["max_branch_loading"] <= 100.
        and report["pcc_closed"] == [0, 0]
    )
    return report

def static(app, pf, state, mode, demand):
    journal = []
    for policy in ("all", "critical"):
        for lost in ("none", "A", "B", "C", "D"):
            event = "NONE" if lost == "none" else "SUP_OUT_LINE_BESS_" + lost
            for h, plan in demand.items():
                count = 4 if lost == "none" else 3
                case = dict(plan)
                load = sum(-float(case[n + "_p_mw"]) for n in (LOADS if policy == "all" else CRITICAL))
                for name in PCS:
                    case[name + "_p_mw"] = 0.0 if name == f"BESS_{lost}" else load / count
                if policy == "critical":
                    for n in LOADS[4:]:
                        case[n + "_p_mw"] = 0.0
                requested = {n: -float(case[n + "_p_mw"]) for n in LOADS}
                cmds = []
                ident = f"{policy}_{lost}"
                try:
                    state.prepare(mode["T4-M21"], case, event)
                    for n in LOADS[4:] if policy == "critical" else ():
                        state.o["SW_" + n].on_off = 0
                        state.o[n].outserv = 1
                    ns.execute(app, pf, "ComLdf", state.ldf.Execute, cmds)
                    entry = state_row(state, ident, h, requested, event, bool(app.IsLdfValid()), cmds)
                except Exception as exc:
                    entry = dict(case=ident, hour=h, scenario=event, solved=False, error=str(exc), log=cmds)
                journal.append(entry)
                save(HERE / "h7674_pf_static.json", journal)
                print("T4-static", ident, h, entry.get("solved"), entry.get("gate"), flush=True)
    return journal

def tune_motor(state):
    record = ARCHIVE / "2026-12-10/route-v0.2/interlock/rms_20261210_180401_826203/exports/run.json"
    prior = __import__("json").loads(record.read_text(encoding="utf-8-sig"))
    effective = {**prior["native_type"], **prior["rms_equivalent"], **prior["effective_type"]}
    prepared = {}
    for name in ("MOTOR_I", "MOTOR_II"):
        motor = state.o[name]
        for key in ("i_mode", "i_trans", "puSI", "i_cage", "frequ", "nppol", "ugn", "cosn",
                    "effic", "anend", "rstr", "xstr", "xm", "rrtrA", "xrtrA", "aiazn",
                    "coazn", "amkzn", "aslkp", "pgn", "tag"):
            if key in effective:
                motor.typ_id.SetAttribute(key, effective[key]["value"])
        motor.mdmex = 2.0
        prepared[name] = {k: get(motor.typ_id, k) for k in (
            "pgn", "ugn", "anend", "tag", "rstr", "xstr", "xm", "rrtrA", "xrtrA")}
    return dict(parameters=prepared, base_sha256=sha(record), source=str(record.relative_to(ROOT)))

def dynamic(app, pf, context, state, fine, lost, shed_general=False):
    tag = f"B1_{'three' if lost else 'four'}"
    if shed_general:
        tag += "_critical"
    result = {"case": tag, "shed_general_at_s": .55 if shed_general else None, "hour": HOUR, "lost_bess_collector_at_pcc_open": "A" if lost else None,
              "rms_end_s": 8.0, "step_s": fine, "commands": [], "t_on_s": FAULT_TIME,
              "same_requested_network_load_as_archived_hour": True}
    path = HERE / (f"h7674_dynamic_{tag}.json")
    try:
        pq, caps, taps, operating = rms.inputs(ROOT, context, state, "unplanned")
        assert operating["hour"] == HOUR
        result["operating_point"] = operating
        result["motor_model"] = tune_motor(state)
        block, units = rms.prepare_sources(app, state, "B1", "s007" if lost else "unplanned", pq, caps, taps)
        ns.execute(app, pf, "BlkDef.Check", block.Check, result["commands"])
        ns.execute(app, pf, "ComLdf", state.ldf.Execute, result["commands"])
        for _ in range(6):
            mismatch = state.o[rms.PCC].GetAttribute("m:Q:bus1") - operating["annual_pcc_q_mvar"]
            if abs(mismatch) < .02:
                break
            for conv, _, _, _ in units.values():
                qcap = max(0.0, conv.sgn**2 - conv.pgini**2) ** .5
                conv.qgini = max(-qcap, min(qcap, conv.qgini + mismatch / len(units)))
            ns.execute(app, pf, "ComLdf reactive balancing", state.ldf.Execute, result["commands"])
        values = ns.initialize_group(units, "B1")
        result["controller"] = values
        events = app.GetFromStudyCase("IntEvt")
        ns.reset_events(events)
        ns.switch(events, "H7674_open_grid", state.o["SW_PCC_MINE_35"], FAULT_TIME, False)
        if lost:
            ns.switch(events, "OUT_BESS_A_collector", state.o["SW_LINE_BESS_A"], FAULT_TIME, False)
            ns.switch(events, "OUT_BESS_A_local", units["BESS_A"][3], FAULT_TIME, False)
        if shed_general:
            for name in LOADS[4:]:
                ns.switch(events, "SHED_" + name, state.o["SW_" + name], .55, False)
        channels = rms.select_channels(state, units, "unplanned")
        for name in LOADS:
            obj = state.o[name]
            channels.extend(((obj, "m:P:bus1", f"{name}_P_mw"), (obj, "m:Q:bus1", f"{name}_Q_mvar")))
            if name.startswith("MOTOR_"):
                channels.append((obj, "s:speed", f"{name}_speed_pu"))
        wave = ns.run_rms(app, pf, "H7674_"+tag, events, channels, 8.0, result["commands"], step=fine)
        write_table(HERE / f"h7674_dynamic_{tag}.csv", wave)
        tail = [r for r in wave if r["time_s"] >= 7.5]
        after = [r for r in wave if r["time_s"] > FAULT_TIME + 2 * fine]
        before = [r for r in wave if .25 <= r["time_s"] <= .4]
        result.update(
            expected_units_in_service=[k for k in units if not (lost and k == "BESS_A")],
            min_site_voltage_pu=min(r[key+"_u_pu"] for r in after for key in rms.SITES),
            max_site_voltage_pu=max(r[key+"_u_pu"] for r in after for key in rms.SITES),
            frequency_min_hz=min(r[key+"_frequency_hz"] for r in after
                                 for key in units if not (lost and key == "BESS_A")),
            pcc_before_avg_mw=sum(r["pcc_p_mw"] for r in before)/len(before),
            pcc_after_final_mw=wave[-1]["pcc_p_mw"],
            sites_90pct=[b for b in rms.SITES if min(r[b+"_u_pu"] for r in after) >= FLOOR_PU],
            pcs_trip={k:max(r[k+"_trip"] for r in after) for k in units},
            quality_warning_messages=[x for cmd in result["commands"] if cmd["command"]=="ComSim" for x in cmd["warnings"]],
            critical={k: {
                "avg_before_mw": sum(r[k+"_P_mw"] for r in before)/len(before),
                "min_after_mw": min(r[k+"_P_mw"] for r in after),
                "min_tail_mw": min(r[k+"_P_mw"] for r in tail),
                "min_tail_speed_pu": min(r[k+"_speed_pu"] for r in tail) if k.startswith("MOTOR_") else None,
            } for k in CRITICAL}
        )
        result["first_seconds_screen"] = (
            not any("不收敛" in w or "converg" in w.lower() for w in result["quality_warning_messages"])
            and result["sites_90pct"] == list(rms.SITES)
            and all(v["min_after_mw"] > 0.0 and v["min_tail_mw"] >= .9 * v["avg_before_mw"]
                    and (v["min_tail_speed_pu"] is None or v["min_tail_speed_pu"] >= .9)
                    for v in result["critical"].values())
            and all(not v for k,v in result["pcs_trip"].items() if not (lost and k == "BESS_A"))
        )
        print("dynamic", tag, result["first_seconds_screen"], result["min_site_voltage_pu"],
              result["frequency_min_hz"], flush=True)
    except Exception as exc:
        result.update(error=str(exc), traceback=traceback.format_exc())
        print("dynamic error", tag, str(exc), flush=True)
    save(path, result)

def energy(records):
    plan = table(SECTIONS / "source/delivery/p_curves.csv")
    soc_read = [float(plan[i]["Y0001__SOC"]) for i in (HOUR-1, HOUR)]
    start_soc = min(soc_read)
    assert soc_read == [.30, .30]
    totals = []
    per_unit = []
    for case in dict.fromkeys(r["case"] for r in records):
        short = [r for r in records if r["case"] == case]
        if not all(r["solved"] for r in short):
            totals.append(dict(case=case, quality=False, error="Contains unresolved PowerFactory flow") )
            continue
        active = [k for k,v in short[0]["sources"].items() if v is not None]
        need = sum(max(r["sources"][k][0], 0.) for r in short for k in active) / EFF
        demand_named = sum(sum(r["requested_mw"].values()) for r in short)
        lower = max(need, demand_named/EFF)  # Do not convert any under-served load into an energy saving.
        by_unit = []
        for key in active:
            unit_need = sum(max(r["sources"][key][0], 0.) for r in short) / EFF
            row = dict(case=case, source=key, dc_energy_need_mwh=unit_need, soc_end=start_soc - unit_need/(CAP_MWH*SOH),
                       req_soc_from_05=.05+unit_need/(CAP_MWH*SOH), req_soc_from_10=.10+unit_need/(CAP_MWH*SOH))
            per_unit.append(row)
            by_unit.append(row)
        totals.append(dict(
            case=case, quality=True, active_units=len(active), demand_ac_mwh=demand_named, pf_source_ac_mwh=need*EFF,
            measured_dc_need_mwh=need, demand_protective_dc_mwh=lower, max_source_apparent_mva=max(r["max_pcs_mva"] for r in short),
            min_site_u=min(r["min_site_u"] for r in short), static_gates=all(r["gate"] for r in short),
            soc_initial_proxy=start_soc, measured_worst_soc_at_120_min=min(r["soc_end"] for r in by_unit),
            budget_at_floor_05_mwh=(start_soc-.05)*CAP_MWH*SOH*len(active),
            budget_at_floor_10_mwh=(start_soc-.10)*CAP_MWH*SOH*len(active),
            measured_req_soc_at_floor_05=max(r["req_soc_from_05"] for r in by_unit),
            measured_req_soc_at_floor_10=max(r["req_soc_from_10"] for r in by_unit),
            measured_req_bol_mwh_at_floor_05=max(r["dc_energy_need_mwh"] for r in by_unit)/((start_soc-.05)*SOH),
            measured_req_bol_mwh_at_floor_10=max(r["dc_energy_need_mwh"] for r in by_unit)/((start_soc-.10)*SOH)
        ))
    write_table(HERE / "h7674_2h_limits.csv", totals)
    if per_unit:
        write_table(HERE / "h7674_2h_units.csv", per_unit)
    save(HERE / "h7674_energy_assumptions.json", {
        "calendar": "T4 Y0001 H7674 2026-11-16 18:00 through H7675; blockwise constant 1 h",
        "post_island_mode": "T4-M21", "capacities_mwh_bol": 4*CAP_MWH,
        "capacities_basis": "sections/projects/tr4/README.md registry 100 MW / 400 MWh, equal-unit assumption; source topology batteries[].energy_mwh absent",
        "soc_prefault_from_dispatch": soc_read, "soc_range": [.05, .95], "conservative_floor": .10,
        "efficiency_assumption": EFF, "soh_assumption": SOH,
        "vendor_confirmed": False, "auxiliary_load_included": False,
        "static_losses_included_in_powerfactory_readback": True,
        "source_dispatch_sha256": sha(SECTIONS / "source/delivery/p_curves.csv"),
        "critical_load_mapping_from_aggregate": list(CRITICAL),
        "dynamic_first_seconds_scope": "power and bus-voltage screen without equipment-specific low-voltage transfer/trip curves",
    })

def main():
    ap = ArgumentParser(description=__doc__)
    ap.add_argument("--part", choices=("static", "dynamic4", "dynamic3", "dynamic3critical"), default="static")
    ap.add_argument("--step", type=float, default=.0025)
    arg = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    pfd = sha(SOURCE)
    with os.add_dll_directory(str(PF)):
        os.environ["PATH"] = str(PF)+os.pathsep+os.environ["PATH"]
        app, pf = engine(Path(tempfile.mkdtemp(prefix="TR4_supply_H7674_")).resolve())
        project, context, state, mode, demand = setup(app)
        if arg.part == "static":
            records = static(app, pf, state, mode, demand)
            energy(records)
        else:
            dynamic(app, pf, context, state, arg.step, arg.part.startswith("dynamic3"), arg.part.endswith("critical"))
        if app.GetActiveProject() == project:
            project.Deactivate()
    assert sha(SOURCE) == pfd

if __name__ == "__main__":
    main()
