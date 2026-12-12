"""Opening and thermal duty for T4, traced switching times and local-terminal duties."""
import csv
import itertools
import json
import math
import os
from pathlib import Path
import sys
import tempfile
from collections import Counter

OUT=Path(__file__).resolve().parent
CARDS=OUT.parents[1]/"tr4_v03_20261211/t4_module_cards"
sys.path.insert(0,str(CARDS))
from scan import FaultBank, PF, SOURCE, engine, sha, value, FEEDERS, STATION
from relay_check import get_window

PHASES="ABC"
METHODS=("complete","iec_max")
RATED_BREAKING_KA=31.5
RATED_THERMAL_S=3.0
RATED_MAKING_KA=80.0
TAU_CANDIDATE_S=.045
TAU_STRESS_S=.060
RATED_THERMAL_ENERGY=RATED_BREAKING_KA**2*RATED_THERMAL_S
GRID_MODES=("M19","M20","M22","M23")
KIND={"3PH":"3psc","LL":"2psc","LLG":"2pgf","LG":"spgf"}

def rows(path):
    with path.open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f))

def put(path, records):
    fields=list(dict.fromkeys(key for line in records for key in line))
    with path.open("w",encoding="utf-8-sig",newline="") as handle:
        writer=csv.DictWriter(handle,fieldnames=fields)
        writer.writeheader()
        writer.writerows(records)

def breakers(bank):
    # Each end is the actual branch at its opening device. Primary breakers are
    # explicit ElmCoup objects made by the module study. The LV transformers
    # use the same series path as their cubicle switch.
    b={key:{"object":bank.breakers["CB_"+key],"plus":"bus1","minus":"bus2",
            "breaker":"CB_"+key,"kv":10.} for key in FEEDERS}
    for end in ("NEW","LOAD"):
        key="ST35_"+end
        b[key]={"object":bank.breakers["CB_"+key],"plus":"bus1","minus":"bus2",
                "breaker":"CB_"+key,"kv":35.}
    b["TIE10"]={"object":bank.o["SW_TIE_LOAD_10"],"plus":"bus1","minus":"bus2",
                "breaker":"SW_TIE_LOAD_10","kv":10.}
    for side in ("I","II"):
        key=f"TR_{side}_LV"
        b[key]={"object":bank.o[f"TR_MAIN_{side}"],"plus":"buslv","minus":"bushv",
                "breaker":f"SW_TR_MAIN_{side}_LV","kv":10.}
    return b

def kind_for(relay):
    return relay if relay in FEEDERS else "ST35_"+relay.split("_")[-1].upper()

def initial_cases(bank):
    # Same IEC hot/max and nominal complete branches, with detailed breaker
    # duties at both strength assumptions. The four inverter island cases
    # retain all eight archived points; S006 has a single BESS sensitivity.
    mymodes=[(mode,"S003",None,4) for mode in GRID_MODES]
    for row in bank.sections.values():
        if row["state"]=="I" and all(not float(row[g+"_p_mw"]) for g in ("GEN_A","GEN_B")):
            for limit in (1.5,1.1):
                mymodes.append(("M21",row["section_id"],limit,4))
    mymodes.extend(("M21","S006",limit,1) for limit in (1.5,1.1))
    return mymodes

def prior_devices(t0,records):
    return sorted({kind_for(row["relay"]) for row in records if row["trace_switch_confirmed_s"]
                   and float(row["trace_switch_confirmed_s"])<t0-1e-6})

def traced_rows():
    grouped={}
    for row in rows(CARDS/"t4_trace_verified.csv"):
        fields=("mode","section","pcs_limit","bess_count","location","fault","scenario")
        key=tuple(row[field] for field in fields)
        grouped.setdefault(key,[]).append(row)
    for key,group in grouped.items():
        for rec in group:
            if rec["trace_switch_confirmed_s"]:
                t=float(rec["trace_switch_confirmed_s"])
                yield key,rec,t,prior_devices(t,group)

def peak_on_branch(obj,kind,side,fault):
    # Native result variables use terminal-specific sides. In asymmetric
    # cases read the phases. The unsuffixed quantity may be phase A.
    tags=[f"{kind}:{side}"] if fault=="3PH" else [f"{kind}:{side}:{p}" for p in PHASES]
    result=[value(obj,tag) for tag in tags]
    return max(result) if all(v is not None for v in result) else None

def phases_on_branch(obj,kind,side,fault):
    if fault=="3PH":
        v=value(obj,f"{kind}:{side}")
        return [v]*3
    return [value(obj,f"{kind}:{side}:{p}") for p in PHASES]

def terminal_values(obj,kind,fault):
    if fault=="3PH":
        return [value(obj,kind)]*3
    return [value(obj,f"{kind}:{p}") for p in PHASES]

def set_shc(bank, method, pos, fault, opening, target=None):
    bank.configure(method,pos,fault)
    command=bank.shc
    command.iBrkTime=0
    command.Ta=opening
    command.Tk=opening
    if command.HasAttribute("Tdc"):
        command.Tdc=opening
    if command.HasAttribute("Tk_dc"):
        command.Tk_dc=opening
    command.iopt_idc=1
    if target is not None:
        command.shcobj=target

def perform(app,pf,command,quality_log,details):
    window=app.GetOutputWindow()
    window.Clear()
    code=command.Execute()
    result=get_window(app,pf)
    ok=(code==0 and app.IsShcValid() and not result["errors"])
    settings={k:command.GetAttribute(k) for k in ("Ta","Tk","iBrkTime","iopt_idc","iopt_mde","iopt_brc","iopt_cur")}
    settings["point"]=command.shcobj.GetFullName()
    quality_log.append(dict(**details,code=code,valid=bool(ok),warnings=result["warnings"],errors=result["errors"],settings=settings))
    return bool(ok),len(result["warnings"])

def earthing_values(bank, station):
    return {"grounding_device":int(not bank.o["ZIG_I"].outserv),
            "earth_capacitance_nf_per_phase":2389.09 if not bank.earth_caps["I"].outserv else None,
            "thermal_assumption": "250 C cable end in IEC maximum; 20 C reference in complete"}

def dc_rise(initial, time, tau):
    return math.sqrt(2)*initial*math.exp(-time/tau)

def phase_estimate(initial, transient, time, tau, method):
    # Complete-method breaker duty is the transient branch current from 120 ms.
    # Before 120 ms the PF correction depends on rotating contributions. When
    # unavailable per branch, sandwich two declared screening approximations.
    if initial is None or transient is None:
        return (None,None,None,None,None)
    ib_proxy=transient if time>=.12 else transient+(initial-transient)*math.exp(-25*time)
    ib_hi=max(initial,transient) if time<.12 else transient
    dc=dc_rise(initial,time,tau)
    initial_dc_sq=2*initial**2
    mean_dc_sq=initial_dc_sq*tau*(-math.expm1(-2*time/tau))/(2*time)
    ith_hi=math.sqrt(max(initial,transient)**2+mean_dc_sq)
    return ib_proxy,ib_hi,dc,ith_hi,ith_hi**2*time

def normal_time(mode,key):
    island=mode=="M21"
    if key in FEEDERS:
        return .27 if island else .37
    if key.startswith("ST"):
        return .115
    if key=="TIE10":
        return .46 if island else .66
    return .66 if island else .96

def connected_equipment(bank, key, props):
    obj=props["object"]
    if obj.outserv:
        return False
    if key in FEEDERS or key.startswith("ST") or key=="TIE10":
        return bool(obj.on_off)
    relay=bank.o[props["breaker"]]
    return bool(relay.on_off)

def run_terminal(app,pf,bank,b,duty,log):
    for mode,section,limit,count in initial_cases(bank):
        for method in (METHODS if mode!="M21" else ("complete",)):
            app.ResetCalculation()
            event=bank.prepare(mode,section,method,limit,count==1)
            if not bank.solve(method):
                log.append(dict(mode=mode,section=section,method=method,note="load flow failed"))
                continue
            for label,props in b.items():
                if not connected_equipment(bank,label,props):
                    continue
                # For an incoming transformer LV switch only the LV branch
                # enters the 10 kV device. Never substitute HV current.
                terminals=([props["plus"],props["minus"]] if not label.startswith("TR_") else [props["plus"]])
                for side,fault in itertools.product(terminals,KIND):
                    # Policy uses modeled opening time when available. A 20 ms
                    # earlier split screens uncertainty between separation and final interruption.
                    nominal=normal_time(mode,label)
                    for part in (nominal,max(.03,nominal-.020)):
                        obj=props["object"]
                        target=obj.GetAttribute(side).GetParent()
                        set_shc(bank,method,FEEDERS[0],fault,part,target)
                        bank.shc.Tk=nominal
                        if bank.shc.HasAttribute("Tk_dc"):
                            bank.shc.Tk_dc=part
                        base=dict(mode=mode,section=section,pcs_limit_pu=limit,bess_count=count,
                            breaker=props["breaker"],branch=obj.loc_name,method=method,event=event,fault=fault,
                            terminal=target.loc_name,branch_side=side,breaking_time_s=part,
                            final_interruption_assumed_s=nominal,contact_time_basis="module trace type time" if label.startswith(("ST","LOAD")) else "T3 design budget",
                            terminal_fault_not_remote=True)
                        ok,warnings=perform(app,pf,bank.shc,log,base)
                        currents={}
                        if ok:
                            for alias,var in (("ikss","m:Ikss"),("ib","m:Ib"),("ith","m:Ith"),("ip","m:ip"),
                                              ("ib_worst_both_directions","m:maxIb"),("ith_worst_both_directions","m:maxIth")):
                                currents[alias+"_ka"]=peak_on_branch(obj,var,side,fault)
                            currents["bus_idc_not_branch_ka"]=max((x for x in terminal_values(target,"m:idc",fault) if x is not None),default=None)
                            seed=currents.get("ikss_ka")
                            if seed is not None:
                                currents["branch_screening_dc_45ms_ka"]=dc_rise(seed,part,TAU_CANDIDATE_S)
                                currents["branch_screening_dc_60ms_ka"]=dc_rise(seed,part,TAU_STRESS_S)
                            ith=currents.get("ith_worst_both_directions_ka")
                            if ith is not None:
                                currents["branch_thermal_max_ka2s"]=ith**2*nominal
                        duty.append(dict(**base,pf_valid=ok,pf_warning_count=warnings,**currents))
            print("terminal",mode,section,limit,count,method,len(duty),flush=True)
            put(OUT/"branch_terminal_duties.csv",duty)
    return duty

def run_trace(app,pf,bank,b,log):
    result=[]
    for identification,rec,opened_at,prior in traced_rows():
        mode,section,cap,count,loc,fault,scenario=identification
        limit=float(cap) if cap else None
        count=int(count)
        key=kind_for(rec["relay"])
        props=b[key]
        app.ResetCalculation()
        event=bank.prepare(mode,section,"complete",limit,count==1)
        for label in prior:
            b[label]["object"].on_off=0
        detail=dict(mode=mode,section=section,pcs_limit_pu=limit,bess_count=count,event=event,fault_location=loc,
                    fault=fault,scenario=scenario,relay=rec["relay"],breaker=props["breaker"],
                    breaker_trace_interrupt_s=opened_at,earlier_open_breakers=";".join(b[x]["breaker"] for x in prior),
                    relay_trace_time_s=rec["native_relay_s"],original_trace_warnings=int(rec["warnings"]))
        flow=bank.solve("complete")
        if not flow:
            result.append(dict(**detail,pf_valid=False,failure="post earlier opening steady state does not initialize"))
            continue
        for part in (opened_at,max(.03,opened_at-.020)):
            set_shc(bank,"complete",loc,fault,part)
            bank.shc.Tk=opened_at
            if bank.shc.HasAttribute("Tk_dc"):
                bank.shc.Tk_dc=part
            ok,warnings=perform(app,pf,bank.shc,log,dict(**detail,contact_time_s=part,method="complete"))
            if not ok:
                result.append(dict(**detail,contact_time_s=part,pf_valid=False,pf_warning_count=warnings))
                continue
            obj=props["object"]
            initial=phases_on_branch(obj,"m:Ikss",props["plus"],fault)
            transient=phases_on_branch(obj,"m:Iks",props["plus"],fault)
            target=bank.target(loc)
            natively_incident=target in (obj.bus1.GetParent(),obj.bus2.GetParent())
            alt_tmp=0.045
            for phase,i1,i2 in zip(PHASES,initial,transient):
                ib,ib_hi,dc,ith,energy=phase_estimate(i1,i2,part,alt_tmp,"complete")
                # Evaluate I²t for final interruption, allowing contact separation
                # to be earlier by 20 ms. A filled cell is a screening result.
                _a,_b,_c,ith_end,energy_end=phase_estimate(i1,i2,opened_at,alt_tmp,"complete")
                dc_stress=dc_rise(i1,part,TAU_STRESS_S) if i1 is not None else None
                # The PF library reports phase A values as unsuffixed for many
                # classes. Preserve all phases and documented variables.
                result.append(dict(**detail,contact_time_s=part,phase=phase,pf_valid=True,pf_warning_count=warnings,
                    initial_ka=i1,transient_ka=i2,natively_incident=bool(natively_incident),
                    ib_ka=ib,ib_screening_upper_ka=ib_hi,ib_semantics="PF branch Iks, PF complete formula Tb>=120ms" if part>=.12
                              else "estimated, unavailable rotating subcomponents at remote branch",
                    idc_screening_45ms_ka=dc,idc_screening_60ms_ka=dc_stress,
                    ith_screening_45ms_ka=ith_end,thermal_screening_45ms_ka2s=energy_end,
                    thermal_reference_ka2s=RATED_THERMAL_ENERGY,
                    branch_specific_dc_model="all measured branch Ikss amplitude treated as offset source for study",
                    pf_branch_r_x_proxy=value(obj,"m:RtoX:"+props["plus"]),
                    fault_bus_idc_separate_ka=terminal_values(target,"m:idc",fault)[PHASES.index(phase)]))
        if len(result)%120<7:
            put(OUT/"branch_trace_duties.csv",result)
    put(OUT/"branch_trace_duties.csv",result)
    print("trace phase records",len(result),flush=True)
    return result

def summarize(terminal,trace,before):
    def xmax(rows,field,flt=None):
        chosen=[r for r in rows if r.get(field) is not None and (flt is None or flt(r))]
        best=max(chosen,key=lambda x:x[field],default=None)
        return best if best is None else {k:best.get(k) for k in ("mode","section","breaker","terminal","fault_location","fault","phase","method",
                                                                  "contact_time_s","breaking_time_s","pf_warning_count",field)}
    terminal_use=lambda r:r["pf_valid"] and not r["pf_warning_count"] and r["bess_count"]==4
    trace_use=lambda r:r["pf_valid"] and not r.get("pf_warning_count",0) and not r["original_trace_warnings"] and r["bess_count"]==4
    return dict(source_pfd_sha256=before,reference=dict(breaking_ka=RATED_BREAKING_KA,peak_ka=RATED_MAKING_KA,
               thermal_ka2s=RATED_THERMAL_ENERGY,thermal_time_s=RATED_THERMAL_S,dc_time_constant_s=TAU_CANDIDATE_S),
               terminal_records=len(terminal),terminal_quality_records=sum(terminal_use(r) for r in terminal),
               trace_phase_records=len(trace),trace_quality_phase_records=sum(trace_use(r) for r in trace),
               terminal_case_status=dict(Counter(f"valid_{str(r['pf_valid'])}_warnings_{r['pf_warning_count']}" for r in terminal)),
               terminal_maximums={key:xmax(terminal,key,terminal_use) for key in
                    ("ib_ka","ib_worst_both_directions_ka","ip_ka","ith_ka","branch_thermal_max_ka2s","branch_screening_dc_45ms_ka")},
               trace_maximums={key:xmax(trace,key,trace_use) for key in
                    ("ib_screening_upper_ka","idc_screening_45ms_ka","idc_screening_60ms_ka","ith_screening_45ms_ka","thermal_screening_45ms_ka2s")},
               inputs_sha256={name:sha(CARDS/name) for name in ("t4_trace_verified.csv","t4_relay_readback.json","k4_island_checks.json")})

def main():
    sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
    before=sha(SOURCE)
    with os.add_dll_directory(str(PF)):
        os.environ["PATH"]=str(PF)+os.pathsep+os.environ["PATH"]
        app,pf=engine(Path(tempfile.mkdtemp(prefix="TR4_Step6_BreakerDuties_")).resolve())
        bank=FaultBank(app)
        b=breakers(bank)
        log=[]
        term=run_terminal(app,pf,bank,b,[],log)
        trace=run_trace(app,pf,bank,b,log)
        (OUT/"duty_comshc_log.json").write_text(json.dumps(log,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")
        summary=summarize(term,trace,before)
        (OUT/"duty_summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")
        print(summary,flush=True)
    assert sha(SOURCE)==before

if __name__=="__main__":
    main()
