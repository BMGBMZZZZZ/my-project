"""Independent expanded T4 native short-circuit protection scan, including both sides."""
import csv
import itertools
import math
import json
import os
from pathlib import Path
import sys
import tempfile
from collections import Counter,defaultdict

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[2]
OLD=ROOT/"outputs/tr4_v03_20261211/t4_module_cards"
TOPO=ROOT/"outputs/tr4_t4_20261210_094015/ci_inputs_20261210/sections/projects/tr4/source/topology/T4/modes.csv"
sys.path.insert(0,str(OLD))
import scan
FEEDERS=("LOAD_I_IMPORTANT","LOAD_I_GENERAL","LOAD_II_IMPORTANT","LOAD_II_GENERAL")
scan.FEEDERS=FEEDERS
from scan import FaultBank,PF,SOURCE,engine,sha,value,table
from relay_setup import RelayModel

COVER={"M19","M20","M21","M22","M23"}
REJECT={"M01","M02","M18","M24"}

def write(name,rows):
    with (HERE/name).open("w",encoding="utf-8-sig",newline="") as handle:
        fields=list(dict.fromkeys(k for r in rows for k in r))
        writer=csv.DictWriter(handle,fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

def save(name,data):
    (HERE/name).write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")

def scenario_refs(bank,row):
    # Same connected-component calculation as the inherited T4 controlled state.
    graph=defaultdict(set)
    def bond(a,b):
        graph[a].add(b)
        graph[b].add(a)
    devices=bank.state.tables
    cut={sw["element"] for sw in devices["switch"] if sw["kind"]=="element" and row[sw["switch_id"]]=="0"}
    for sw in devices["switch"]:
        if sw["kind"]=="bus_bus" and row[sw["switch_id"]]=="1":bond(sw["bus"],sw["other_bus"])
    for key,a,b in (("line","from_bus","to_bus"),("transformer","hv_bus","lv_bus")):
        for asset in devices[key]:
            if next(iter(asset.values())) not in cut:bond(asset[a],asset[b])
    grid_refs=[] if row["pcc"]=="ISLAND" else [("GRID_35_"+row["pcc"],{"MINE":"BUS_LOAD_35_I","NEW":"BUS_NEW_35_I"}[row["pcc"]])]
    gens=[(r["sgen_id"],r["bus"]) for r in devices["static_generator"] if r["sgen_id"] in scan.BESS]
    refs=[]
    covering=set()
    for name,bus in grid_refs+gens:
        if bus in covering:continue
        reached=set()
        queue=[bus]
        while queue:
            current=queue.pop()
            if current in reached:continue
            reached.add(current)
            queue.extend(graph[current]-reached)
        covering|=reached
        refs.append(name)
    return refs

class AllModes(FaultBank):
    def __init__(self,app):
        super().__init__(app)
        super().make_station()
        self.st_lines_I=self.st_lines
        self.st_nodes_I=self.st_nodes
        self.source_modes={r["mode_id"][3:]:r for r in table(TOPO)}
        self.extra_line=end=self.o["LINE_STATION_II"]
        # Opening switches must retain their original topology and measured ends.
        remote=end.bus2
        from_bus=end.bus1.GetParent()
        to_bus=end.bus2.GetParent()
        nodes=[self.make_term("ST35_II_P"+k,35.) for k in ("95","50","05")]
        end.bus2=nodes[0].CreateObject("StaCubic","Incoming")
        end.dline=.05
        self.st_nodes_II=nodes
        self.st_lines_II=[end]
        for i,frac in enumerate((.45,.45,.05)):
            child=self.grid.CreateObject("ElmLne",f"ST35_II_SEG_{i+2}")
            child.bus1=nodes[i].CreateObject("StaCubic","Out")
            child.bus2=nodes[i+1].CreateObject("StaCubic","In") if i<2 else remote
            child.typ_id=end.typ_id
            child.dline=frac
            self.st_lines_II.append(child)
        self.add_breaker("CB_ST35_II_LOAD",end,"bus1")
        self.add_breaker("CB_ST35_II_NEW",self.st_lines_II[-1],"bus2")
        for location in ("NEW","LOAD"):
            scan.BUSES[location+"35_II"]="BUS_"+location+"_35_II"
        self.classifications=[]
        self.pcc={}
        self.status={}
        self.install_modes()
    def make_station(self):
        # Avoid repeating the parent build when adding the second physical circuit.
        return
    def install_modes(self):
        sf=self.app.GetProjectFolder(self.ctx.iface.v("folders.scenarios"))
        prefix=self.ctx.iface.v("project.scenario_prefix")
        for code,spec in self.source_modes.items():
            mode=dict(mode=code,old_legal=spec["legal"],old_violations=spec["violations"],
                      pcc=spec["pcc"],mode_class="cover" if code in COVER else "not_admitted" if code in REJECT else "candidate",
                      covers_requirements=code in COVER or spec["pcc"]=="ISLAND")
            self.classifications.append(mode)
            self.pcc[code]=spec["pcc"]
            self.status[code]=mode["mode_class"]
            if code in self.modes:
                mode["case_basis"]="existing five-way PF handover with previous interlock"
                continue
            cfg=dict(self.modes["M21"])
            cfg.update(mode_id=spec["mode_id"],pcc=spec["pcc"])
            for switch in ("SW_TIE_NEW_35","SW_TIE_LOAD_35","SW_TIE_LOAD_10"):
                cfg[switch]=spec[switch]
            for ext in ("MINE","NEW"):
                cfg["SW_PCC_"+ext+"_35"]=str(int(spec["pcc"]==ext))
            if spec["pcc"]=="ISLAND":
                cfg["SW_ZIG_I"]="1"
                cfg["SW_ZIG_II"]=str(int(spec["n_islands"]=="2"))
            else:
                cfg["SW_ZIG_I"]=cfg["SW_ZIG_II"]="0"
            if code in ("M10","M11","M12"):
                # Existing interlock rule: a live transfer with the comparable
                # receiving side requires the selected main LV incomer open.
                cfg["SW_TR_MAIN_I_LV"]=cfg["SW_TR_MAIN_I_HV"]="0"
                mode["case_basis"]="post-transfer with main transformer I disconnected"
            else:
                mode["case_basis"]="legacy candidate topology, no admission inferred"
            refs=scenario_refs(self,cfg)
            mode["refs"]=";".join(refs)
            mode["tiebits"]="".join(cfg[k] for k in ("SW_TIE_NEW_35","SW_TIE_LOAD_35","SW_TIE_LOAD_10"))
            self.modes[code]=cfg
            src=self.state.actions["T4-M21","NONE"][0]
            self.state.actions[spec["mode_id"],"NONE"]=[dict(src,mode_id=spec["mode_id"],references_after=";".join(refs),
                allowed=str(int(code not in REJECT)))]
            assert sf.CreateObject(self.ctx.cls("scenario"),prefix+spec["mode_id"]) is not None
    def target(self,loc):
        if loc.startswith("II_"):
            return self.st_nodes_II[("0.95","0.50","0.05").index(loc[3:])]
        return super().target(loc)
    def prepare(self,mode,section,point,pcs=None,single=False):
        event=super().prepare(mode,section,point,pcs,single)
        if self.pcc[mode]=="ISLAND":
            # S006 is dark. Keep an inactive PV emulator out of the fault calculation.
            if not any(float(self.sections[section][n+"_p_mw"]) for n in scan.PV):
                for n in scan.PV:self.o[n].outserv=1
            if single:
                for n in scan.BESS[1:]:
                    self.o[n].outserv=1
                    self.o["SW_LINE_"+n].on_off=0
                for c in self.state.secondary.values():c.outserv=1
        for cap in self.earth_caps.values():
            cap.qcapn=2*math.pi*50*(2389.09-2*269.779192)*1e-9*100.
        return event

def configure_relays(bank):
    model=RelayModel(bank.app)
    cfg={}
    for key in FEEDERS:
        cfg[key]=model.overcurrent("R_"+key,bank.breakers["CB_"+key],
              330. if key.endswith("IMPORTANT") else 770.,.20,ct_primary=1200.)
    for circuit in ("I","II"):
        pfx="CB_ST35_" if circuit=="I" else "CB_ST35_II_"
        for name,other in (("NEW","LOAD"),("LOAD","NEW")):
            c=bank.breakers[pfx+name]
            d=bank.breakers[pfx+other]
            key=f"{circuit}_{name}"
            cfg["87_"+key]=model.differential("R87_"+key,c,d,150.,.03,ct_primary=1200.,
                slope_one_pct=20.,slope_two_pct=20.,unrestrained_a=40000.)
            cfg["67_"+key]=model.overcurrent("R67_"+key,c,860.,.60,ct_primary=1200.,
                direction=1,torque_angle_deg=45.)
    return cfg

def nominal(tag,zone):
    if tag.startswith("87"):return .03
    return (.3 if zone==1 else .2) if tag in FEEDERS else (.9 if zone==1 else .6)

def scan_modes(bank,pf,cfg,brief):
    rows=[]
    blocks=[]
    ldf_and_modes=[]
    mode_names=list(bank.source_modes) if not brief else ["M03","M19","M21","M22","M24"]
    plan=[]
    for mode in mode_names:
        island=bank.pcc[mode]=="ISLAND"
        for method,limit in (("complete",1.5),("complete",1.1)) if island else (("iec_min",None),("iec_max",None)):
            for signal in ("verified_mode","loss_default"):
                plan.append((mode,island,method,limit,signal))
    locations=(*FEEDERS,"0.05","0.50","0.95","II_0.05","II_0.50","II_0.95",*scan.BUSES)
    if brief:locations=(FEEDERS[2],"II_0.50","NEW35_II")
    for mode,island,method,limit,signal in plan:
        bank.app.ResetCalculation()
        section="S006" if island else "S003"
        classed=bank.status[mode]
        try:
            event=bank.prepare(mode,section,method,limit)
            valid=bank.solve(method)
        except (AttributeError,RuntimeError,ValueError) as error:
            ldf_and_modes.append(dict(mode=mode,plan_signal=signal,method=method,prefault_valid=False,error=str(error)))
            continue
        zone=2 if island or signal=="loss_default" else 1
        for tag,pr in cfg.items():
            pr.set_delay(nominal(tag,zone))
        ldf_and_modes.append(dict(mode=mode,plan_signal=signal,method=method,pcs_limit=limit,event=event,zone=zone,
                                   mode_class=classed,prefault_valid=bool(valid),prefault=bank.state.last))
        late_warnings=[]
        for loc in locations:
            for fault in (("3PH",) if brief else ("3PH","LL","LLG","LG")):
                spec=dict(mode=mode,mode_class=classed,plan_signal=signal,zone=zone,method=method,pcs_limit=limit,
                          case=section,location=loc,fault=fault,pre_valid=int(valid))
                bank.configure(method,loc,fault,protect=True)
                win=bank.app.GetOutputWindow()
                win.Clear()
                rc=bank.shc.Execute()
                native_ok=rc==0 and bank.app.IsShcValid()
                warning=list(win.GetContent(pf.OutputWindow.MessageType.Warn) or [])
                error=list(win.GetContent(pf.OutputWindow.MessageType.Error) or [])
                if warning or error or not native_ok:
                    late_warnings.append(dict(**spec,native_rc=rc,warning=warning,error=error))
                aimed=("I" if loc in ("0.05","0.50","0.95") else "II" if loc.startswith("II_") else "")
                for tag,pr in cfg.items():
                    t=value(pr.relay,"c:yout") if native_ok and not error else None
                    valid_t=t if t is not None and 0<=t<100 else None
                    m=value(pr.relay,"c:Imax") if native_ok and not error else None
                    if tag==loc and loc in FEEDERS:
                        expected="no_trip" if fault=="LG" else "trip"
                    elif tag.startswith("87_"):
                        expected=("trip" if aimed and tag.split("_")[1]==aimed and fault!="LG" else
                                  "scope_gap" if aimed and tag.split("_")[1]==aimed else "no_trip")
                    else:
                        expected="back_up"
                    assessment=("prefault_invalid" if not valid else "not_admitted_diagnostic" if classed=="not_admitted" else
                                "native_invalid" if not native_ok or error else
                                "K4_substitute_needed" if island and fault!="3PH" else
                                "numerical_warning" if warning else
                                "expected_operated" if expected=="trip" and valid_t is not None else
                                "expected_no_trip" if expected=="no_trip" and valid_t is None else
                                "missing_main_trip" if expected=="trip" else
                                "unexpected_trip" if expected=="no_trip" else "recorded")
                    rows.append(dict(**spec,relay=tag,expected=expected,assessment=assessment,rc=rc,warning_count=len(warning),
                        phase_CT_primary_A=m*1000 if m is not None else None,
                        command_s=valid_t,prospective_open_s=valid_t+.06 if valid_t is not None else None,
                        nominal_command_s=nominal(tag,zone)))
        blocks.extend(late_warnings)
        print(mode,method,limit,signal,len(rows),valid,flush=True)
        write("t4_mode_scan.csv",rows)
        save("t4_mode_warnings.json",blocks)
        save("t4_mode_prefault.json",ldf_and_modes)
    write("t4_mode_register.csv",bank.classifications)
    aggregate={}
    for (mode,signal),obs in itertools.groupby(sorted(rows,key=lambda r:(r["mode"],r["plan_signal"])),key=lambda r:(r["mode"],r["plan_signal"])):
        aggregate[f"{mode}/{signal}"]=dict(Counter(r["assessment"] for r in obs))
    save("t4_all_modes_check.json",dict(results=aggregate,sources={str(x):sha(x) for x in (SOURCE,TOPO)}))
    return rows

if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    before=sha(SOURCE)
    with os.add_dll_directory(str(PF)):
        os.environ["PATH"]=str(PF)+os.pathsep+os.environ["PATH"]
        app,pf=engine(Path(tempfile.mkdtemp(prefix="T4_ALL_MODE_Protection_")).resolve())
        bank=AllModes(app)
        cfg=configure_relays(bank)
        scan_modes(bank,pf,cfg,"--trial" in sys.argv)
    assert before==sha(SOURCE)
