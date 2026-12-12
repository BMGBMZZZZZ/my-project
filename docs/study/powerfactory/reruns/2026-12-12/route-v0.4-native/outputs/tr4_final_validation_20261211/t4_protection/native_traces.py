"""Native T4 short-circuit tracing and protection failure topology witnesses."""
import argparse
from collections import defaultdict
import itertools
import os
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT/"outputs/tr4_full_closure_20261211/step78"))
from t4_all_modes import AllModes, PF, SOURCE, configure_relays, engine, nominal, sha
from relay_check import make_events, trace_point
from relay_setup import RelayModel
from trace_audit import switch_confirmed
from weak_feed import write
import json

GROUPS = tuple(itertools.product((1, 2), repeat=3))
INCOMERS = ("SW_TR_MAIN_I_LV", "SW_TR_MAIN_II_LV")
TIE = "SW_TIE_LOAD_10"
FEEDER_TESTS = ("LOAD_I_IMPORTANT", "LOAD_I_GENERAL")
LOCAL_SOURCES = {"I": ("SW_GEN_A", "SW_MOTOR_I"), "II": ("SW_GEN_B", "SW_MOTOR_II")}
FAULTS = ("3PH",)
SCREEN = "complete"


def save(name, data):
    (HERE/name).write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False)+"\n",
                           encoding="utf-8")


def prepare(bank, mode):
    bank.app.ResetCalculation()
    bank.prepare(mode, "S006" if mode == "M21" else "S003", SCREEN, 1.1 if mode == "M21" else None)
    return bool(bank.solve(SCREEN))


def setup(bank):
    cfg = configure_relays(bank)
    model = RelayModel(bank.app)
    for name, phase_pickup in {INCOMERS[0]:2200., INCOMERS[1]:2200., TIE:1300.}.items():
        terminal = bank.o[name]
        if terminal.GetClassName() == "StaSwitch":
            section = "I" if name == INCOMERS[0] else "II"
            terminal = bank.add_breaker("CB_STUDY_TR_"+section+"_LV", bank.o["TR_MAIN_"+section],"buslv")
        cfg[name] = model.overcurrent("R_" + name, terminal, phase_pickup, .6,ct_primary=2400.)
    return cfg


def zone_config(cfg, feeder, zone, candidate=False):
    requested = dict(zip((feeder, TIE, *INCOMERS), (zone[0],zone[1],zone[2],zone[2])))
    for tag, p in cfg.items():
        group = requested.get(tag, zone[0])
        if tag == TIE:
            delay = .60 if group == 1 else .40
        elif tag in INCOMERS:
            delay = .90 if group == 1 else .60
        else:
            delay = nominal(tag,group)
        if candidate and tag.startswith("67_"):
            delay = 1.20 if group == 1 else .80
        if candidate and len(set(zone)) > 1:
            if tag == TIE:
                delay = .60
            elif tag in INCOMERS:
                delay = .90
            elif tag.startswith("67_"):
                delay = 1.20
        p.set_delay(delay)
        p.relay.outserv = 0


def t0(result, p):
    item = result.get("initial",{}).get(p.relay.loc_name,{})
    return item.get("device_time_s")


def opened_devices(result, cfg):
    out = {}
    for tag, p in cfg.items():
        label = p.relay.loc_name
        key = p.breaker.loc_name
        time = switch_confirmed(result["steps"],label,key)
        if time is not None:
            identity = tag if tag in INCOMERS else key
            out[identity] = min(time, out.get(identity,time))
    return out


def preshort(bank, pf, cfg, trace, events, mode, location, zone, fault="3PH", skip=(), block=None, candidate=False):
    prefault = prepare(bank,mode)
    zone_config(cfg,location,zone,candidate=candidate)
    for tag in skip:
        cfg[tag].relay.outserv = 1
    bank.configure(SCREEN,location,fault,protect=True)
    tag = "fail_" + block if block else "normal"
    result = trace_point(bank,pf,cfg,trace,events,location,fault,tag)
    errors = sum(len(step["output"]["errors"]) for step in result["steps"])
    warnings = sum(len(step["output"]["warnings"]) for step in result["steps"])
    result.update(prefault_valid=prefault, open_readbacks=opened_devices(result,cfg),
                  step_errors=errors,step_warnings=warnings)
    return result


def branch_term(obj, side):
    cubicle = obj.GetAttribute(side)
    return cubicle.GetParent().loc_name if cubicle else None


def topology(bank, target):
    neighbors = defaultdict(set)
    for cls, ends in (("ElmCoup", ("bus1","bus2")), ("ElmLne", ("bus1","bus2")),
                      ("ElmTr2", ("bushv","buslv"))):
        for branch in bank.app.GetCalcRelevantObjects("*."+cls, 1):
            if branch.outserv or (cls == "ElmCoup" and not branch.on_off):
                continue
            cubicles = [branch.GetAttribute(side) for side in ends]
            if any(c and any(not q.on_off for q in c.GetContents("*.StaSwitch",0)) for c in cubicles):
                continue
            a,b = (branch_term(branch,side) for side in ends)
            if a and b:
                neighbors[a].add(b)
                neighbors[b].add(a)
    stack, reached = [target.loc_name], set()
    while stack:
        at = stack.pop()
        if at not in reached:
            reached.add(at)
            stack.extend(neighbors[at]-reached)
    refs = {}
    for name in ("GRID_35_MINE","GRID_35_NEW","GEN_A","GEN_B","BESS_A","BESS_B","BESS_C","BESS_D",
                 "PV_A","PV_B","PV_C","PV_D","MOTOR_I","MOTOR_II"):
        asset = bank.o[name]
        cubicle = asset.GetAttribute("bus1")
        connected = cubicle and not any(not q.on_off for q in cubicle.GetContents("*.StaSwitch",0))
        if connected and not asset.outserv and branch_term(asset,"bus1") in reached:
            refs[name] = "transient_motor_infeed_check" if name in ("MOTOR_I","MOTOR_II") else "source"
    return refs


def terminal_fault_ka(target):
    if not target.HasAttribute("m:Ikss"):
        return None
    value = target.GetAttribute("m:Ikss")
    return float(value) if value is not None and value >= 0 else None


def snap(bank, pf, mode, loc, contacts):
    prepare(bank,mode)
    app = bank.app
    app.ResetCalculation()
    for name in contacts:
        if not (bank.breakers.get(name) or bank.o.get(name)):
            raise KeyError(name)
        obj = bank.breakers.get(name) or bank.o[name]
        obj.on_off = 0
    target = bank.target(loc)
    native_contacts = {key:int((bank.breakers.get(key) or bank.o[key]).on_off) for key in contacts}
    assert all(v == 0 for v in native_contacts.values())
    refs = topology(bank,target)
    ldf_rc = bank.state.ldf.Execute()
    energized = bool(target.IsEnergized())
    healthy = {f"LOAD10_{side}":bool(bank.o[f"BUS_LOAD_10_{side}"].IsEnergized())
               for side in ("I","II")}
    actual_fault = None
    commands = dict(ldf_rc=ldf_rc)
    out = app.GetOutputWindow()
    out.Clear()
    if energized:
        bank.configure(SCREEN,loc,"3PH",protect=False)
        shc_rc = bank.shc.Execute()
        commands.update(shc_rc=shc_rc,shc_valid=bool(app.IsShcValid()))
        if not shc_rc and app.IsShcValid():
            actual_fault = terminal_fault_ka(target)
    return dict(requested_open=tuple(contacts), observed_contacts=native_contacts, graph_sources=refs,
                fault_terminal_energized=energized, remaining_fault_ka=actual_fault,
                healthy_10kv=healthy, commands=commands,
                warnings=list(out.GetContent(pf.OutputWindow.MessageType.Warn) or []))


def feeder_cases(bank,pf,cfg,trace,events):
    rows, details = [],{}
    for mode in ("M19","M20","M21","M22","M23"):
        transfer = mode in ("M22","M23")
        incomer = INCOMERS[1] if transfer else INCOMERS[0]
        modes = GROUPS if transfer else [(a,a,b) for a,b in itertools.product((1,2),repeat=2)]
        expected_main = lambda feeder: "CB_"+feeder
        for loc, zone in itertools.product(FEEDER_TESTS,modes):
            main = preshort(bank,pf,cfg,trace,events,mode,loc,zone)
            first = TIE if transfer else incomer
            keys = (mode,loc,str(zone))
            normal = main["open_readbacks"]
            planned_margin = t0(main,cfg[first])
            if planned_margin is not None and expected_main(loc) in normal:
                planned_margin -= normal[expected_main(loc)]
            rf = preshort(bank,pf,cfg,trace,events,mode,loc,zone,skip=(loc,))
            fail_margin = t0(rf,cfg[incomer]) if transfer else None
            if fail_margin is not None and TIE in rf["open_readbacks"]:
                fail_margin -= rf["open_readbacks"][TIE]
            else:
                fail_margin = None
            rows.append(dict(mode=mode,location=loc,feeder_zone=zone[0],tie_zone=zone[1],incomer_zone=zone[2],
                             main_feeder_start_s=t0(main,cfg[loc]), main_feeder_open_s=normal.get(expected_main(loc)),
                             simultaneous_first_backup_command_s=t0(main,cfg[first]),
                             normal_selective=set(normal)=={expected_main(loc)}, main_margin_s=planned_margin,
                             refusal_tie_command_s=t0(rf,cfg[TIE]), refusal_tie_open_s=rf["open_readbacks"].get(TIE),
                             refusal_incomer_command_s=t0(rf,cfg[incomer]),
                             refusal_incomer_open_s=rf["open_readbacks"].get(incomer),
                             refusal_first_backup_selective=set(rf["open_readbacks"])=={first},
                             tie_vs_incomer_margin_s=fail_margin,
                             main_all_open=json.dumps(normal,sort_keys=True),
                             refusal_all_open=json.dumps(rf["open_readbacks"],sort_keys=True),
                             main_code=main["code"],refusal_code=rf["code"],
                             same_metering_groups=int(len(set(zone)) == 1),
                             clean_prefault=main["prefault_valid"] and rf["prefault_valid"],
                             main_warning_count=main["step_warnings"],refusal_warning_count=rf["step_warnings"]))
            details["/".join(keys)] = dict(normal=main,refusal=rf)
        print("feeder groups", mode, len(rows), flush=True)
    write("mixed_group_native.csv",rows)
    save("mixed_group_native_detail.json",details)
    return rows


def branch_bf_and_pilot(bank,pf,cfg,trace,events):
    rows, evidence = [], {}
    for mode in ("M19","M20","M21","M22","M23"):
        is_island = mode == "M21"
        transfer = mode in ("M22","M23")
        zone = (2,2,2) if is_island else (1,1,1)
        to_open = TIE if transfer else INCOMERS[0]
        loc = "LOAD_I_IMPORTANT"
        stuck = "CB_"+loc
        native = preshort(bank,pf,cfg,trace,events,mode,loc,zone,block=stuck)
        substitute = (to_open, *LOCAL_SOURCES["I"])
        first = snap(bank,pf,mode,loc,())
        short_path = snap(bank,pf,mode,loc,(to_open,))
        final = snap(bank,pf,mode,loc,substitute)
        main_cmd = t0(native,cfg[loc])
        key="/".join((mode,loc,"feeder_breaker_blocked"))
        evidence[key] = dict(native=native,before=first,first_substitute=short_path,final_substitute=final)
        residual = short_path["graph_sources"]
        rows.append(dict(mode=mode,case="feeder_breaker_blocked",location=loc,native_blocked=stuck,
                         initiating=cfg[loc].relay.loc_name,initiating_s=main_cmd,
                         native_open=json.dumps(native["open_readbacks"]), first_analogues=";".join(short_path["requested_open"]),
                         first_remaining_sources=";".join(residual), first_fault_ka=short_path["remaining_fault_ka"],
                         tested_substitute=";".join(substitute),final_fault_energized=final["fault_terminal_energized"],
                         final_sources=";".join(final["graph_sources"]),
                         final_healthy_II=final["healthy_10kv"]["LOAD10_II"],
                         budget_s=(main_cmd+.25+.06) if main_cmd is not None else None))
        strong = "LOAD" if mode in ("M19","M22") else "NEW"
        weak = "NEW" if strong == "LOAD" else "LOAD"
        line_loc = "II_0.05" if is_island else "II_0.50"
        weak_cb = "CB_ST35_II_"+weak
        strong_cb = "CB_ST35_II_"+strong
        weak_diff = "87_II_"+weak
        strong_diff = "87_II_"+strong
        pilot = preshort(bank,pf,cfg,trace,events,mode,line_loc,zone,skip=(weak_diff,))
        main_cmd = t0(pilot,cfg[strong_diff])
        no_dtt = snap(bank,pf,mode,line_loc,(strong_cb,))
        dtt = snap(bank,pf,mode,line_loc,(strong_cb,weak_cb))
        evidence["/".join((mode,line_loc,"weak_end_dtt"))] = dict(native=pilot,without_dtt=no_dtt,with_dtt=dtt)
        rows.append(dict(mode=mode,case="weak_end_dtt",location=line_loc,initiating=cfg[strong_diff].relay.loc_name,
                         initiating_s=main_cmd,native_open=json.dumps(pilot["open_readbacks"]),
                         first_analogues=strong_cb,first_remaining_sources=";".join(no_dtt["graph_sources"]),
                         first_fault_ka=no_dtt["remaining_fault_ka"],tested_substitute=weak_cb,
                         final_fault_energized=dtt["fault_terminal_energized"],
                         final_sources=";".join(dtt["graph_sources"]),final_healthy_II=dtt["healthy_10kv"]["LOAD10_II"]))
        for side in ("NEW","LOAD"):
            stuck_line_cb = "CB_ST35_II_"+side
            healthy_line_cb = "CB_ST35_II_"+("LOAD" if side=="NEW" else "NEW")
            off = "SW_TIE_"+side+"_35"
            cuts = ((off,"SW_LINE_BESS_C","SW_LINE_BESS_D","SW_LINE_PV_C","SW_LINE_PV_D","SW_ZIG_II")
                    if side == "NEW" else (off,"SW_TR_MAIN_II_HV"))
            native = preshort(bank,pf,cfg,trace,events,mode,line_loc,zone,block=stuck_line_cb)
            after_opp = snap(bank,pf,mode,line_loc,(healthy_line_cb,))
            partial = snap(bank,pf,mode,line_loc,(healthy_line_cb,off))
            cleared = snap(bank,pf,mode,line_loc,(healthy_line_cb,*cuts))
            main_cmd = t0(native,cfg["87_II_"+side])
            evidence["/".join((mode,line_loc,"failed_line_end_"+side))] = dict(
                native=native, opposite_open=after_opp, bus_tie_only=partial, substitute=cleared)
            rows.append(dict(mode=mode,case="line_breaker_blocked_"+side,location=line_loc,native_blocked=stuck_line_cb,
                             initiating=cfg["87_II_"+side].relay.loc_name,initiating_s=main_cmd,
                             native_open=json.dumps(native["open_readbacks"]),first_analogues=healthy_line_cb,
                             first_remaining_sources=";".join(after_opp["graph_sources"]),
                             first_fault_ka=after_opp["remaining_fault_ka"],
                             tie_only_remaining_sources=";".join(partial["graph_sources"]),
                             tested_substitute=";".join(cuts),final_fault_energized=cleared["fault_terminal_energized"],
                             final_sources=";".join(cleared["graph_sources"]),
                             final_healthy_II=cleared["healthy_10kv"]["LOAD10_II"],
                             budget_s=(main_cmd+.25+.06) if main_cmd is not None else None))
        print("breaker failure and DTT",mode,len(rows),flush=True)
    write("native_trace_and_external_isolation.csv",rows)
    save("native_trace_and_external_isolation_detail.json",evidence)
    return rows


def mitigation_cases(bank,pf,cfg,trace,events):
    data, evidence = [], {}
    for mode in ("M19","M20","M21","M22","M23"):
        transfer = mode in ("M22","M23")
        zones = ((1,1,1),(2,2,2),(1,1,2),(2,1,2),(1,2,2),(2,2,1)) if transfer else (
                (1,1,1),(2,2,2),(1,1,2),(2,2,1))
        first_backup = TIE if transfer else INCOMERS[0]
        for zone, loc in itertools.product(zones,FEEDER_TESTS):
            normal = preshort(bank,pf,cfg,trace,events,mode,loc,zone,candidate=True)
            refused = preshort(bank,pf,cfg,trace,events,mode,loc,zone,skip=(loc,),candidate=True)
            key = "/".join((mode,str(zone),loc))
            evidence[key] = dict(normal=normal,refusal=refused)
            opens = refused["open_readbacks"]
            data.append(dict(key=key,mode=mode,loc=loc,applied_group="".join(str(a) for a in zone),
                             guarded_transition=len(set(zone))>1,
                             normal_only_feeder=set(normal["open_readbacks"])=={"CB_"+loc},
                             refusal_only_first_backup=set(opens)=={first_backup},backup_s=opens.get(first_backup),
                             extra_switches=";".join(sorted(set(opens)-{first_backup})),
                             normal_warnings=normal["step_warnings"],refusal_warnings=refused["step_warnings"],
                             native_code_normal=normal["code"],native_code_refusal=refused["code"]))
    # Internal 87L is unchanged. With 87L unavailable the extra grade is sampled as
    # an upper budget where the local 67 both starts and confirms its opening.
    for mode, zone, pos in (("M19",(1,1,1),"II_0.50"),("M20",(1,1,1),"II_0.50"),
                            ("M21",(2,2,2),"II_0.05"),("M22",(1,1,1),"II_0.50"),("M23",(1,1,1),"II_0.50")):
        main = preshort(bank,pf,cfg,trace,events,mode,pos,zone,candidate=True)
        fallback = preshort(bank,pf,cfg,trace,events,mode,pos,zone,skip=("87_II_NEW","87_II_LOAD"),candidate=True)
        key = "/".join((mode,str(zone),pos))
        evidence[key] = dict(differential=main,both_87_unavailable=fallback)
        data.append(dict(key=key,mode=mode,loc=pos,applied_group="".join(str(a) for a in zone),
                         guarded_transition=False, native_87_main=json.dumps(main["open_readbacks"]),
                         native_67_fallback=json.dumps(fallback["open_readbacks"]),
                         pcs_budget_if_all_ends_timing_proven_s=(2.-max(fallback["open_readbacks"].values())
                           if {"CB_ST35_II_NEW","CB_ST35_II_LOAD"} <= fallback["open_readbacks"].keys() else None),
                         normal_warnings=main["step_warnings"],refusal_warnings=fallback["step_warnings"],
                         native_code_normal=main["code"],native_code_refusal=fallback["code"]))
    write("mitigation_candidate_pf.csv",data)
    save("mitigation_candidate_pf_detail.json",evidence)
    print("mitigation candidate",len(data),flush=True)
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--part",choices=["groups","failure","all","candidate","followup"],default="all")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    original = sha(SOURCE)
    scratch = ROOT/"tmp"/"tr4_t4_protection_pf"
    scratch.mkdir(parents=True,exist_ok=True)
    with os.add_dll_directory(str(PF)):
        os.environ["PATH"] = str(PF)+os.pathsep+os.environ["PATH"]
        app,pf = engine(Path(tempfile.mkdtemp(prefix="proof_",dir=scratch)).resolve())
        bank = AllModes(app)
        cfg = setup(bank)
        trace, events = make_events(bank)
        save("native_study_source.json",dict(source=str(SOURCE.relative_to(ROOT)),sha256=original,
             relay_readback={tag:device.readback() for tag,device in cfg.items()},
             commands=sorted(name for name in dir(trace) if "Switch" in name)))
        if args.part in ("groups","all"):
            feeder_cases(bank,pf,cfg,trace,events)
        if args.part in ("failure","all","followup"):
            branch_bf_and_pilot(bank,pf,cfg,trace,events)
        if args.part in ("candidate","followup"):
            mitigation_cases(bank,pf,cfg,trace,events)
        app.ResetCalculation()
        bank.project.Deactivate()
    assert sha(SOURCE)==original
    print("source_sha256", original, flush=True)


if __name__ == "__main__":
    main()
