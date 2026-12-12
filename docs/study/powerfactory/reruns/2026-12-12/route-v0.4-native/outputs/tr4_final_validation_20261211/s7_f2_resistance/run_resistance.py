"""Sweep EvtShc resistance in the native S7 F2 hard-cap PowerFactory projects."""
from argparse import ArgumentParser
import csv
import gzip
import json
from hashlib import sha256
import math
from pathlib import Path
import sys
import traceback

HERE = Path(__file__).resolve().parent
PF_RESULT = HERE.parents[1] / "tr4_s7_f2_hardcap_20261211"
RUNTIME = HERE.parents[2] / "tmp/tr4_s7_f2_resistance"
PACKAGE = PF_RESULT / "S7_F2_1p1In_HardCap.pfd"
sys.path.insert(0, str(PF_RESULT))
from run_projection import e, ns
from recovery import IN_A, numerical
from native_voltage import channels as native_channels

CASES = {"LL_main": ("LF2", 1), "LL_backup": ("BC10", 1),
         "LLG_main": ("LF2", 3), "LLG_backup": ("BC10", 3)}
ON = .5
STOP = 2.4
CAP = 1.1 * IN_A
PHASES = "ABC"


def current_channels(obj, prefix):
    return [(obj, f"m:I:bus1:{phase}", f"{prefix}_I{phase}") for phase in PHASES]


def prepare(app, project, case):
    assert project.Activate() == 0
    inc, sim, ldf = [app.GetFromStudyCase(key) for key in ("ComInc", "ComSim", "ComLdf")]
    events = inc.p_event
    fault, = events.GetContents("*.EvtShc", 0)
    wanted, code = CASES[case]
    assert (fault.i_shc, fault.p_target.loc_name, fault.time) == (code, "F2", ON)
    assert not events.GetContents("*.EvtSwitch", 1)
    sources = [q for q in app.GetCalcRelevantObjects("*.ElmGenstat") if not q.outserv and q.IsEnergized()]
    assert {q.loc_name for q in sources} == {"GFM_ESS2"}
    assert not [q for q in app.GetCalcRelevantObjects("*.ElmXnet") if not q.outserv and q.IsEnergized()]
    gfm, = sources
    frame, = gfm.GetParent().GetContents("GFM_frame_ESS2.ElmComp", 0)
    controller, = [q for q in frame.pelm if q and q.GetClassName()=="ElmDsl" and q.loc_name=="Droop Control"]
    relays = {r.loc_name[2:]: r for r in project.GetContents("R_*.ElmRelay", 1)
              if r.GetParent().GetClassName()=="StaCubic"}
    assert set(relays) == {"FX1", "LF1", "LF2", "BC10"}
    disabled = "LF2" if wanted == "BC10" else ""
    assert [name for name, relay in relays.items() if relay.outserv] == ([disabled] if disabled else [])
    lines = {q.loc_name: q for q in app.GetCalcRelevantObjects("*.ElmLne")}
    buses = {q.loc_name: q for q in app.GetCalcRelevantObjects("*.ElmTerm")}
    motor, = [q for q in app.GetCalcRelevantObjects("*.ElmAsm") if q.loc_name == "D7_Motor_1"]
    channels = current_channels(gfm, "ES2")
    channels += [(controller, "s:trip", "PCS_trip"), (motor, "s:speed", "Motor1_speed")]
    channels += [(buses[name], "m:u1", f"U_{name}") for name in ("L1", "L2", "F2")]
    channels += [(buses["F2"], f"m:u:{phase}", f"F2_U{phase}") for phase in PHASES]
    blocks_by_relay = {}
    settings = {}
    for label, relay in relays.items():
        blocks = {block.loc_name: block for block in relay.GetContents("*", 1)}
        oc = blocks["I> (50-51)" if label.startswith("LF") else "I>>>"]
        out = blocks["Output Logic"]
        branch = out.pBreaker if label=="BC10" else lines.get(label)
        if branch:
            channels += current_channels(branch, label)
        channels.append((out.pBreaker, "m:closed", f"{label}_closed"))
        settings[label] = {"pickup_A": oc.Ipsetr*relay.cctprim/relay.cctsec,
                           "breaker_delay_s": out.Tbrkopen,
                           "timer_s": blocks["tI>"].Tdelay if "tI>" in blocks else oc.Tset}
        if label != disabled:
            channels += [(relay, "s:yout", f"{label}_trip"), (oc, "s:y_s", f"{label}_oc")]
            if "U< (I>)" in blocks:
                uv = blocks["U< (I>)"]
                settings[label]["minimum_line_voltage_pu"] = uv.Uset
                channels.append((uv, "s:yout", f"{label}_permit"))
        if label=="BC10":
            direction = blocks["VI angle directional"]
            channels.append((direction, "s:fwd_A", "BC10_fwd_A"))
        blocks_by_relay[label] = (relay, oc, blocks)
    channels += native_channels(blocks_by_relay, disabled)
    assert {label for _, _, label in channels} >= {f"{wanted}_I{phase}" for phase in PHASES}
    return inc, sim, ldf, events, fault, wanted, relays, channels, settings


def first_time(rows, key, threshold=.5, low=False):
    return next((r["time_s"]-ON for r in rows
                 if (r.get(key, 1.) < threshold if low else r.get(key, 0.) > threshold)), None)


def longest(rows, test):
    start = None
    duration = 0.
    for row in rows:
        if test(row):
            if start is None:
                start = row["time_s"]
            duration = max(duration, row["time_s"]-start)
        else:
            start = None
    return duration


def peak(row, name):
    return 1000 * max(abs(row[f"{name}_I{phase}"]) for phase in PHASES)


def summarize(rows, wanted, relays, settings, alarms, stop):
    active = [r for r in rows if r["time_s"]>=ON-1e-9]
    opens = {label: first_time(active, f"{label}_closed", low=True) for label in relays}
    opens = {label: at for label, at in opens.items() if at is not None}
    trips = {label: first_time(active, f"{label}_trip") for label in relays}
    trips = {label: at for label, at in trips.items() if at is not None}
    first_open = min(opens.values(), default=stop-ON)
    faulted = [r for r in active if r["time_s"]<=ON+first_open+1e-8]
    settled = [r for r in faulted if r["time_s"]>=ON+.035-1e-8]
    after = [r for r in rows if r["time_s"]>=ON+first_open+.025-1e-9]
    limit_A, limit_t, limit_phase = max((1000*abs(r[f"ES2_I{p}"]),r["time_s"]-ON,p)
                                       for r in faulted for p in PHASES)
    end = rows[-1]
    qualified_calc = abs(end["time_s"]-stop)<1e-6 and not alarms
    dead_branch_A = max((peak(r,wanted) for r in after), default=None) if opens else None
    checks = dict(
        expected_open=opens.keys()=={wanted} and trips.keys()=={wanted},
        breaker_delay_ok=(wanted in opens and wanted in trips and
                          abs(opens[wanted]-trips[wanted]-settings[wanted]["breaker_delay_s"])<.0006),
        current_limit=limit_A<=CAP+1e-6,
        healthy_recovery=(.9<=end["U_L1"]<=1.10 and end["Motor1_speed"]>=.9 and
                          end["U_F2"]<.05 and dead_branch_A is not None and dead_branch_A<.01 and
                          (end["U_L2"]>=.9 if wanted=="LF2" else end["U_L2"]<.05)),
        no_PCS_trip=all(r["PCS_trip"]<.5 for r in active),
    )
    rel = {}
    for name in ("LF2","BC10"):
        if not any(f"{name}_oc" in r for r in faulted):
            continue
        def permit(r):
            return r.get(f"{name}_permit",0.)>.5
        def direction(r):
            return name != "BC10" or any(r.get(f"BC10_fwd_{p}",0.)>.5 for p in PHASES)
        secondary = [min(r[f"{name}_Ull_{p}_secondary_V"] for p in PHASES)
                     for r in settled]
        rel[name] = dict(first_oc_s=first_time(faulted,f"{name}_oc"),
                         first_permission_s=first_time(faulted,f"{name}_permit"),
                         first_fwd_s=min((t for p in PHASES
                                          if (t:=first_time(faulted,f"BC10_fwd_{p}")) is not None),
                                         default=None) if name=="BC10" else None,
                         oc_above_setting_longest_s=longest(faulted,lambda r:peak(r,name)>=settings[name]["pickup_A"]),
                         permission_longest_s=longest(faulted,permit),
                         native_pickup_longest_s=longest(faulted,lambda r:r[f"{name}_oc"]>.5),
                         directed_permission_longest_s=longest(faulted,lambda r:permit(r) and direction(r)),
                         native_pickup_and_permission_longest_s=longest(faulted,lambda r:r[f"{name}_oc"]>.5 and permit(r)),
                         ct_sample_peak_after_35ms_A=max((peak(r,name) for r in settled),default=None),
                         secondary_min_V_after_35ms=min(secondary,default=None))
    if not qualified_calc:
        category = "solver_invalid"
    elif all(checks.values()):
        category = "pass"
    elif opens:
        category = "wrong_branch" if opens.keys()!={wanted} else "other_fail"
    else:
        category = "no_clear"
    return dict(category=category, qualified_calc=qualified_calc, checks=checks,
                opens_s=opens, trips_s=trips, ESS2_faulted_peak_A=limit_A,
                ESS2_peak_time_s=limit_t, ESS2_peak_phase=limit_phase,
                branch_after_open_plus25ms_A=dead_branch_A, relays=rel,
                L1_final_pu=end["U_L1"], L2_final_pu=end["U_L2"], F2_final_pu=end["U_F2"],
                motor1_final_pu=end["Motor1_speed"], last_s=end["time_s"])


def run_point(app, pf, prepared, case, resistance, dt, output, stage, stop=STOP):
    inc, sim, ldf, events, fault, wanted, relays, channels, settings = prepared
    rf_label = f"{resistance:.6f}".rstrip("0").rstrip(".").replace(".", "p")
    label = f"{case}_{rf_label}ohm"
    report = dict(case=case, stage=stage, dt_s=dt, expected=wanted, Rf_ohm=resistance,
                  category="runner_error", settings=settings, commands=[], stop_s=stop)
    app.ResetCalculation()
    for old in events.GetContents("*.EvtSwitch", 1):
        old.Delete()
    output.mkdir(parents=True,exist_ok=True)
    fault.R_f = resistance
    report["fault_readback"] = dict(code=fault.i_shc, target=fault.p_target.loc_name,
                                    time_s=fault.time, R_f=fault.R_f, R_f_unit=fault.GetAttributeUnit("R_f"),
                                    X_f=fault.X_f, phases=fault.GetAttribute("i_pspg") if fault.HasAttribute("i_pspg") else None)
    assert math.isclose(fault.R_f, resistance, abs_tol=1e-7)
    report["input_events"] = [dict(kind=x.GetClassName(),target=x.p_target.loc_name,time_s=x.time)
                              for x in events.GetContents("*",0)]
    inc.dtgrd = dt
    sheet = ns.monitor(app,inc,"F2_Resistance",channels)
    vec = app.GetActiveStudyCase().CreateObject("IntVec","F2_Resistance_Readings")
    try:
        try:
            for kind,cmd in (("ComLdf",ldf),("ComInc",inc)):
                ns.execute(app,pf,kind,cmd.Execute,report["commands"])
            for endpoint in (.535,.92,1.26,stop):
                sim.tstop=endpoint
                ns.execute(app,pf,f"ComSim {endpoint}",sim.Execute,report["commands"])
        except RuntimeError as exc:
            report["simulation_error"]=str(exc)
        report["numerical_warnings"] = {x["command"]:x["warning_count"] for x in report["commands"]
                                       if any(numerical(line) for line in x["warnings"])}
        if "simulation_error" in report:
            report["numerical_warnings"]["simulation_failure"]=1
        rows = ns.read_wave(sheet,channels,vec)
        report.update(summarize(rows,wanted,relays,settings,report["numerical_warnings"],stop))
        report["generated_events"]=[dict(target=x.p_target.loc_name,time_s=x.time) for x in events.GetContents("*.EvtSwitch",1)]
        trace=output/(label+".csv.gz")
        with gzip.open(trace,"wt",encoding="utf-8",newline="") as sink:
            writer=csv.DictWriter(sink,fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        report["trace"]=trace.name
    except Exception as exc:
        report.update(error=str(exc), traceback=traceback.format_exc())
    finally:
        vec.Delete()
        app.ResetCalculation()
        sheet.Delete()
    ns.write_json(output/(label+".json"),report)
    print(stage,case,resistance,report["category"],report.get("opens_s"),report.get("numerical_warnings"),
          report.get("error",""),flush=True)
    return report


def changes(data):
    grid=sorted(data.items())
    return [(x,y) for (x,a),(y,b) in zip(grid,grid[1:]) if a["category"]!=b["category"]]


def use_voltage_limits(relays, settings, lf, bc):
    for name, relay in relays.items():
        gate = next((q for q in relay.GetContents("*",1) if q.loc_name=="U< (I>)"),None)
        if gate is None:
            continue
        value = bc if name=="BC10" else lf
        gate.Usetr=100*value
        assert abs(gate.Uset-value)<1e-5
        settings[name]["minimum_line_voltage_pu"]=gate.Uset


def main():
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("--points",type=float,nargs="+",default=[0,.25,.5,1,2,4,8,16,32])
    parser.add_argument("--refine",type=int,default=4)
    parser.add_argument("--pick",nargs="+",choices=CASES,default=list(CASES))
    parser.add_argument("--fine",action="store_true")
    parser.add_argument("--tolerance",action="store_true",help="Check opposing LF2/BC10 voltage gate error at the base pass and the refined pass side.")
    parser.add_argument("--extended",action="store_true",help="Run valid first non-clearing point to 3.2 s.")
    parser.add_argument("--fault-only",action="store_true")
    parser.add_argument("--seed",help="Index folder from coarse run, relative to this study.")
    parser.add_argument("--out",default="sweep")
    args=parser.parse_args()
    assert all(x>=0 and math.isfinite(x) for x in args.points)
    output=HERE/args.out
    basis=sha256(PACKAGE.read_bytes()).hexdigest()
    seeds={}
    if args.seed:
        earlier=json.loads((HERE/args.seed/"index.json").read_text(encoding="utf-8"))
        assert earlier["PFD_sha256"]==basis and earlier["fault_only"]==args.fault_only
        seeds=earlier["cases"]
    output.mkdir(parents=True,exist_ok=False)
    with ns.engine(e.PF,RUNTIME,"PF_F2_resistance_") as (app,pf,db):
        print("PF workspace",db,flush=True)
        user=app.GetCurrentUser()
        imp=user.CreateObject("ComPfdimport","Load_sealed_F2")
        imp.g_file,imp.g_target,imp.activatePrj=str(PACKAGE),user,0
        assert imp.Execute()==0
        projects={p.loc_name:p for p in user.GetContents("*.IntPrj",0)}
        index={}
        keys=("Rf_ohm","category","stage")
        for case in args.pick:
            project=projects["S7_F2_"+case.upper()]
            prepared=prepare(app,project,case)
            if args.fault_only:
                for load_drop in prepared[3].GetContents("*.EvtLod",1):
                    load_drop.Delete()
            points={item["Rf_ohm"]:item for item in seeds.get(case,{}).get("grid",[])}
            if not points:
                for resistance in sorted(set(args.points)):
                    points[resistance]=run_point(app,pf,prepared,case,resistance,.0005,output,"coarse")
            base_pass=max((r for r, x in points.items() if x["category"]=="pass"),default=None)
            for _ in range(args.refine):
                for left,right in changes(points):
                    if right-left>.03125:
                        resistance=(left+right)/2
                        points[resistance]=run_point(app,pf,prepared,case,resistance,.0005,output,"refined")
            index[case]=dict(grid=[{k:data[k] for k in keys} for _,data in sorted(points.items())],
                             change_brackets_ohm=changes(points), fine=[], extended=[], tolerance=[])
            if args.fine:
                candidates={left for left,_ in changes(points)}|{right for _,right in changes(points)}
                index[case]["fine"]=[{k:data[k] for k in keys} for value in sorted(candidates)
                         for data in [run_point(app,pf,prepared,case,value,.00025,output/"fine","fine")]]
            if args.extended:
                failure=min((r for r, x in points.items() if x["category"]=="no_clear"),default=None)
                if failure is not None:
                    data=run_point(app,pf,prepared,case,failure,.0005,output/"extended","extended",3.2)
                    index[case]["extended"]=[{k:data[k] for k in keys}]
            if args.tolerance:
                pass_side=max((r for r, x in points.items() if x["category"]=="pass"),default=None)
                use_voltage_limits(prepared[6],prepared[8],.39,.38)
                candidates={r for r in (base_pass,pass_side) if r is not None}
                index[case]["tolerance"]=[{k:data[k] for k in keys} for value in sorted(candidates)
                         for data in [run_point(app,pf,prepared,case,value,.0005,output/"tolerance","tolerance")]]
            app.ResetCalculation()
            assert project.Deactivate()==0
            ns.write_json(output/"index.json",dict(PFD_sha256=basis,fault_only=args.fault_only,
                seed=args.seed,cases=index))
    assert sha256(PACKAGE.read_bytes()).hexdigest()==basis


if __name__=="__main__":
    main()

