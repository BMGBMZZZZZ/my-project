"""Run the two T4 station circuits across existing and conditional neutral arrangements."""
import csv
import json
from itertools import product
from math import cos, pi, sin, sqrt
import os
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT/"outputs/tr4_full_closure_20261211/step78"))
from t4_all_modes import AllModes, PF, SOURCE, configure_relays, engine, nominal, sha, value
from relay_check import EVENT_CODE, make_events, trace_point

# EvtShc uses integer codes; ComShc uses independent text selectors.
EVENT_CODE.update(LG=2, LLG=3)
from trace_audit import switch_confirmed

PHASES = "ABC"
INTERNAL = tuple((c, f"{p}{frac}") for c, p in (("I",""),("II","II_")) for frac in ("0.05","0.50","0.95"))
EXTERNAL = ("NEW35","LOAD35","NEW35_II","LOAD35_II")
RESISTANCES = (0., 10., 25., 50., 100., 200., 500., 1000.)
NEUTRALS = ("baseline", "coil_49A", "res_400A")
SCENARIOS = (
    ("M19","S003","iec_min",None), ("M19","S003","iec_max",None),
    ("M20","S003","iec_min",None), ("M20","S003","iec_max",None),
    ("M22","S003","iec_min",None), ("M22","S003","iec_max",None),
    ("M23","S003","iec_min",None), ("M23","S003","iec_max",None),
    ("M21","S006","complete",1.5), ("M21","S006","complete",1.1),
)
U_PHASE_V = 35000./sqrt(3)
PICKUP_A = 150.
SLOPE = 0.20
CT_BOUND = .05


def output(name,data):
    (HERE/name).write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)+"\n",encoding="utf-8")


def table(name,result):
    fields = list(dict.fromkeys(key for row in result for key in row))
    with (HERE/name).open("w",encoding="utf-8-sig",newline="") as handle:
        writer = csv.DictWriter(handle,fieldnames=fields)
        writer.writeheader()
        writer.writerows(result)


def pol(magnitude, degrees):
    a = degrees*pi/180.
    return magnitude*complex(cos(a),sin(a))


def phasors(branch,side,fault):
    if fault == "3PH":
        magnitude = value(branch, f"m:Ikss:{side}")
        angle = value(branch, f"m:phii:{side}")
        return [pol(1000*magnitude,angle + shift) for shift in (0.,-120.,120.)] if magnitude is not None and angle is not None else None
    magnitudes = [value(branch, f"m:Ikss:{side}:{p}") for p in PHASES]
    angles = [value(branch, f"m:phii:{side}:{p}") for p in PHASES]
    return [pol(1000*m, a) for m,a in zip(magnitudes,angles)] if None not in magnitudes+angles else None


def protection_metrics(ph1,ph2):
    error = [CT_BOUND*(abs(a)+abs(b)) for a,b in zip(ph1,ph2)]
    diff = [abs(a+b) for a,b in zip(ph1,ph2)]
    bias = [(abs(a)+abs(b))/2 for a,b in zip(ph1,ph2)]
    # Retain phase current as restraint for a dedicated residual element.
    # Independent unequal CT errors bound the residual using all six
    # measured phase currents, rather than 5% of the residual itself.
    res_diff = abs(sum(ph1)+sum(ph2))
    res_error = sum(error)
    phases_high = max((d+e)/max(PICKUP_A,SLOPE*r*(1-CT_BOUND)) for d,e,r in zip(diff,error,bias))
    phases_low = max(max(0.,d-e)/max(PICKUP_A,SLOPE*r*(1+CT_BOUND)) for d,e,r in zip(diff,error,bias))
    return dict(ideal_phase_diff_a=max(diff), robust_phase_stability_ratio=phases_high,
                robust_phase_sensitivity=phases_low,new_residual_a=abs(sum(ph1)),load_residual_a=abs(sum(ph2)),
                residual_diff_a=res_diff,residual_ct_error_a=res_error,
                residual_diff_low_a=max(0.,res_diff-res_error),residual_diff_high_a=res_diff+res_error,
                max_restraint_a=max(bias),
                phases_new_abc_a=json.dumps([[c.real,c.imag] for c in ph1]),
                phases_load_abc_a=json.dumps([[c.real,c.imag] for c in ph2]))


def apply_neutral(bank,neutral,terminal,original):
    objects = bank.state.rows["earthing_transformer"]
    for key, settings in original.items():
        device = bank.o[key]
        for param,val in settings.items():
            device.SetAttribute(param,val)
    if neutral == "baseline":
        return {}
    key, = (n for n, row in objects.items() if row["bus"] == terminal)
    # Use exactly one studied return point in the connected 35 kV island.
    for n in objects:
        switch = objects[n]["switch"]
        bank.o[switch].on_off = int(n == key)
        bank.o[n].outserv = int(n != key)
    device = bank.o[key]
    device.ignd = 0
    if neutral == "res_400A":
        device.Re = max(0., U_PHASE_V/400. - device.R0/3.)
        device.Xe = 0.
    else:
        device.Re = .2
        device.Xe = max(0., U_PHASE_V/(1.08*49.08)-device.X0/3.)
    return dict(name=key, bus=terminal, neutral_ohm=[device.Re,device.Xe],
                internal_ohm=[device.R0,device.X0], in_service=not device.outserv, iintgnd=device.iintgnd, ignd=device.ignd)


def calculate(app, pf, bank, config, method, location, fault, ohms):
    bank.configure(method,location,fault,protect=True,resistance=ohms)
    win=app.GetOutputWindow()
    win.Clear()
    rc=bank.shc.Execute()
    ok=rc==0 and app.IsShcValid()
    warning=list(win.GetContent(pf.OutputWindow.MessageType.Warn) or [])
    error=list(win.GetContent(pf.OutputWindow.MessageType.Error) or [])
    target=bank.target(location)
    measured=dict(rc=rc, valid=bool(ok and not error), warnings=len(warning), errors=len(error))
    if ok and not error:
        measured["fault_current_a"] = (value(target,"m:Ikss") if fault=="3PH" else max((value(target,"m:Ikss:"+p) or 0.) for p in PHASES))*1000
        measured["u0_at_fault_pu"] = 0. if fault=="3PH" else value(target,"m:u0")
    readings = {}
    for circuit,ln in (("I",bank.st_lines_I),("II",bank.st_lines_II)):
        a,b = (phasors(ln[-1],"bus2",fault),phasors(ln[0],"bus1",fault)) if measured["valid"] else (None,None)
        row=protection_metrics(a,b) if a is not None and b is not None else {}
        row["new_u0_pu"]=0. if fault=="3PH" else value(ln[-1].bus2.GetParent(),"m:u0")
        row["load_u0_pu"]=0. if fault=="3PH" else value(ln[0].bus1.GetParent(),"m:u0")
        for end in ("NEW","LOAD"):
            for scheme in ("87","67"):
                t = value(config[f"{scheme}_{circuit}_{end}"].relay,"c:yout") if measured["valid"] else None
                row[f"t{scheme}_{end.lower()}_s"] = t if t is not None and 0 <= t < 100. else None
        readings[circuit]=row
    return measured,readings,warning,error


def run(app,pf,brief,trace_only):
    bank=AllModes(app)
    config=configure_relays(bank)
    original={k:{a:bank.o[k].GetAttribute(a) for a in ("R0","X0","Re","Xe","ignd")} for k in bank.state.rows["earthing_transformer"]}
    print("Neutral objects",original,bank.state.rows["earthing_transformer"],flush=True)
    trace,events=make_events(bank)
    rows,logs,traces,prefault=[],[],[],[]
    plan=list(product(SCENARIOS, NEUTRALS, ("BUS_NEW_35_I","BUS_NEW_35_II")))
    plan=[(scenario,neutral,term) for scenario,neutral,term in plan if neutral!="baseline" or term=="BUS_NEW_35_I"]
    if trace_only:
        plan=[r for r in plan if (r[0][0],r[0][2]) in (("M19","iec_min"),("M20","iec_min"),("M21","complete")) and r[1] in ("baseline","res_400A")]
    if brief:
        plan=[r for r in plan if r[0] in (SCENARIOS[0],SCENARIOS[-1])]
    for (mode,scn,method,limit),neutral,term in plan:
        app.ResetCalculation()
        event=bank.prepare(mode,scn,method,limit)
        grounding=apply_neutral(bank,neutral,term,original)
        before=bank.solve(method)
        zone=2 if mode=="M21" else 1
        for tag,stage in config.items():
            stage.set_delay(nominal(tag,zone))
        basis=dict(mode=mode,method=method,section=scn,limit=limit,neutral=neutral,
                   neutral_bus=grounding.get("bus",""),prefault_ok=int(before))
        grid_v={loc:value(bank.target(loc),"m:u") for loc in EXTERNAL}
        prefault.append(dict(**basis,scenario_event=event,grounding=grounding,voltages=grid_v,
                            ldf=bank.state.last))
        targets=[(c,loc,"LG",r) for (c,loc),r in product(INTERNAL,RESISTANCES)]
        targets.extend(("",loc,"LG",r) for loc,r in product(EXTERNAL,(0.,25.,100.,500.)))
        targets.extend(("",loc,fault,0.) for loc,fault in product(EXTERNAL,("3PH","LL")))
        if brief:
            targets=[x for x in targets if x[1] in ("0.50","II_0.50","NEW35","LOAD35") and x[3] in (0.,100.)]
        for aim,loc,fault,resistance in (() if trace_only else targets):
            measured,results,warnings,errors=calculate(app,pf,bank,config,method,loc,fault,resistance)
            if warnings or errors:
                logs.append(dict(**basis,location=loc,fault=fault,rf_ohm=resistance,warnings=warnings,errors=errors))
            for circuit,row in results.items():
                rows.append(dict(**basis,**measured,circuit=circuit,location=loc,classed="internal" if aim==circuit else "external",
                                 fault=fault,rf_ohm=resistance,**row))
        if (mode,method) in (("M19","iec_min"),("M20","iec_min"),("M21","complete")) and neutral in ("baseline","res_400A"):
            for loc in ("0.50","II_0.50","NEW35","LOAD35"):
                bank.configure(method,loc,"LG",protect=True)
                result=trace_point(bank,pf,config,trace,events,loc,"LG")
                observed={tag:switch_confirmed(result["steps"],relay.relay.loc_name,relay.breaker.loc_name)
                          for tag,relay in config.items()}
                traces.append(dict(**basis,location=loc,confirmed_open_s={k:v for k,v in observed.items() if v is not None},raw=result))
            app.ResetCalculation()
        print(mode,method,limit,neutral,term,len(rows),bool(before),flush=True)
    prefix="pilot_" if brief else ""
    output(prefix+"native_earth_traces.json",traces)
    if trace_only:
        return
    table(prefix+"native_earth_points.csv",rows)
    output(prefix+"native_earth_logs.json",logs)
    output(prefix+"native_earth_prefault.json",prefault)
    output(prefix+"basis.json",dict(source_sha=sha(SOURCE),grounding_original=original,phase_current_setting_a=PICKUP_A,
                                  phase_bias=SLOPE,per_phase_CT_error=CT_BOUND))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    before = sha(SOURCE)
    with os.add_dll_directory(str(PF)):
        os.environ["PATH"]=str(PF)+os.pathsep+os.environ["PATH"]
        app,pf=engine(Path(tempfile.mkdtemp(prefix="T4_35kV_earth_")).resolve())
        run(app,pf,"--trial" in sys.argv,"--trace-only" in sys.argv)
    assert sha(SOURCE)==before
