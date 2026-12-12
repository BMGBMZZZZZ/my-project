"""PowerFactory T4 static fault measurements and controlled-state setup."""
import csv
import json
import math
import os
from pathlib import Path
import sys
import tempfile
sys.path.insert(0,str(Path(__file__).resolve().parent))
from probe import HERE, PF, ROOT, SOURCE, activate, engine, sha

SCRIPT_ROOT = ROOT/"TR4_T4_my-project/docs/study"
HAND = SCRIPT_ROOT/"results/pf_handover/T4"
SCRIPTS = SCRIPT_ROOT/"powerfactory/scripts"
ARCH = ROOT/"outputs/tr4_archive/TR4-PF-v0.11-2026-12-11/docs/study/powerfactory/reruns"
BASE = ARCH/"2026-12-10/route-v0.2"
INTERFACE = ROOT/"outputs/tr4_t4_followup/run_20261210_142611_932075/pkg4/interface.json"
OLD = INTERFACE.parents[1]
sys.path.insert(0, str(SCRIPTS))
from pf_common import Context, Interface
from controlled_state import ControlledState, write
from pkg3_qds import native_settings

FAULTS = {"3PH":"3psc","LL":"2psc","LLG":"2pgf","LG":"spgf"}
FEEDERS = ("LOAD_I_IMPORTANT","LOAD_I_GENERAL")
BUSES = {"NEW35":"BUS_NEW_35_I","LOAD35":"BUS_LOAD_35_I","LOAD10_I":"BUS_LOAD_10_I","LOAD10_II":"BUS_LOAD_10_II"}
BESS = ["BESS_"+key for key in "ABCD"]
PV = ["PV_"+key for key in "ABCD"]
IEC = ("M19","M20","M22","M23")
STATION = ("0.05","0.50","0.95",*BUSES)
PHASES = "ABC"

def table(path):
    with path.open(encoding="utf-8-sig",newline="") as handle:
        return list(csv.DictReader(handle))

def save(path, data):
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")

def write_table(path, data):
    fields=list(dict.fromkeys(k for entry in data for k in entry))
    with path.open("w",encoding="utf-8-sig",newline="") as handle:
        writer=csv.DictWriter(handle,fieldnames=fields)
        writer.writeheader()
        writer.writerows(data)

def value(obj,attr):
    try:
        result=obj.GetAttribute(attr)
    except (AttributeError,RuntimeError,ValueError):
        return None
    return result if isinstance(result,(int,float)) and math.isfinite(result) else None

def attributes(obj):
    data={}
    for attr in dir(obj):
        if attr.startswith("_"):continue
        try:
            if obj.HasAttribute(attr):
                data[attr]=[str(obj.GetAttribute(attr))[:260],obj.GetAttributeUnit(attr),obj.GetAttributeDescription(attr)]
        except (AttributeError,RuntimeError,ValueError):pass
    return data

class FaultBank:
    def __init__(self,app):
        self.app=app
        self.project,self.case=activate(app)
        self.ctx=Context("pkg4",Interface(INTERFACE),app)
        self.state=ControlledState(self.ctx)
        self.o=self.state.o
        self.grid=self.state.grid
        self.equip=app.GetProjectFolder("equip")
        self.shc=self.ctx.cmd("short_circuit")
        self.modes={r["mode_id"][3:]:r for r in self.ctx.read("modes.csv")}
        self.sections={r["section_id"]:r for r in self.ctx.read("sections.csv")}
        self.anchors={(r["section_id"],r["element_id"],r["quantity"]):float(r["value"]) for r in table(OLD/"pkg2/exports/pkg2_controls.csv")
                      if r["mode_id"]=="T4-M21" and r["event_id"]=="NONE" and r["value"]!="NA"}
        self.breakers={}
        self.motor_loads={}
        for key in ("I","II"):
            motor=self.o["MOTOR_"+key]
            cub=motor.bus1.GetParent().CreateObject("StaCubic","Static_motor_"+key)
            eq=self.grid.CreateObject("ElmLod","Static_motor_"+key)
            eq.bus1=cub
            eq.typ_id=self.o["LOAD_"+key+"_GENERAL"].typ_id
            eq.outserv=1
            self.motor_loads[key]=eq
        self.make_feeders()
        self.make_station()
        self.z2={n:(self.o[n].r2iec,self.o[n].x2iec) for n in BESS+PV}
        self.circuit_energized={}
        self.native_points=0
    def make_term(self,name,voltage):
        bus=self.grid.CreateObject("ElmTerm",name)
        bus.uknom=voltage
        return bus
    def add_breaker(self,label,branch,end):
        original=branch.GetAttribute(end)
        source=original.GetParent()
        intermediate=self.make_term(label+"_CT_node",source.uknom)
        breaker=self.grid.CreateObject("ElmCoup",label)
        breaker.bus1=original
        breaker.bus2=intermediate.CreateObject("StaCubic","Incoming")
        breaker.on_off=1
        branch.SetAttribute(end,intermediate.CreateObject("StaCubic","Outgoing"))
        self.breakers[label]=breaker
        return breaker
    def make_feeders(self):
        base=self.o["LINE_STATION_I"].typ_id
        feeder_type=self.equip.AddCopy(base,"T4_10kV_proxy")
        feeder_type.uline=10.
        self.feeder_terms={}
        self.feeder_lines={}
        for name in FEEDERS:
            load=self.o[name]
            far=self.make_term("END_"+name,10.)
            old=load.bus1
            load.bus1=far.CreateObject("StaCubic","Load")
            line=self.grid.CreateObject("ElmLne","FDR_"+name)
            line.bus1=old
            line.bus2=far.CreateObject("StaCubic","Incoming")
            line.typ_id=feeder_type
            line.dline=1.
            self.feeder_terms[name]=far
            self.feeder_lines[name]=line
            self.add_breaker("CB_"+name,line,"bus1")
        self.earth_caps={}
        for section,n in (("I",2),("II",0)):
            bus=self.o["BUS_LOAD_10_"+section]
            cap=self.grid.CreateObject("ElmShnt","Study_10kV_C0_"+section)
            cap.bus1=bus.CreateObject("StaCubic",cap.loc_name)
            cap.ushnm=10.
            cap.shtype=2
            cap.iintgnd=1
            cap.qcapn=2*math.pi*50*(2389.09-n*269.779192)*1e-9*100
            cap.ncapx=cap.ncapa=1
            self.earth_caps[section]=cap
    def make_station(self):
        # Build explicit internal nodes so both outer terminal currents can be recorded.
        left=self.o["LINE_STATION_I"]
        self.original_station_corner=left.bus2
        self.st_nodes=[self.make_term("ST35_P"+i,35.) for i in ("95","50","05")]
        self.st_end=left.bus2.GetParent()
        left.bus2=self.st_nodes[0].CreateObject("StaCubic","Incoming")
        left.dline=.05
        self.st_lines=[left]
        for i,distance in enumerate((.45,.45,.05)):
            start=self.st_nodes[i]
            line=self.grid.CreateObject("ElmLne","ST35_SEG_"+str(i+2))
            line.bus1=start.CreateObject("StaCubic","Outgoing")
            line.bus2=(self.st_nodes[i+1].CreateObject("StaCubic","Incoming") if i<2 else self.original_station_corner)
            line.typ_id=left.typ_id
            line.dline=distance
            self.st_lines.append(line)
        self.add_breaker("CB_ST35_LOAD",self.st_lines[0],"bus1")
        self.add_breaker("CB_ST35_NEW",self.st_lines[-1],"bus2")
    def prepare(self,mode,section,point,pcs=None,single=False):
        self.current_mode=mode
        self.current_section=section
        original=self.modes[mode]
        event="OUT_TR_MAIN_I" if mode in ("M22","M23") else "NONE"
        row=dict(self.sections[section])
        if single:
            for name in BESS[1:]:row[name+"_p_mw"]="0"
            row["BESS_A_p_mw"]=str(sum(float(self.sections[section][n+"_p_mw"]) for n in BESS))
        self.state.prepare(original,row,event)
        if event!="NONE":
            self.o["SW_TR_MAIN_I_LV"].on_off=0
            self.o["SW_TIE_LOAD_10"].on_off=1
        for item in self.motor_loads.values():item.outserv=1
        for breaker in self.breakers.values():breaker.on_off=1
        for cap in self.earth_caps.values():
            cap.outserv=0
        if point.startswith("iec"):
            for name in ("MOTOR_I","MOTOR_II"):self.o[name].outserv=int(point=="iec_min")
        if mode=="M21":
            for name in PV:
                self.o[name].outserv=int(all(float(row[p+"_p_mw"])==0 for p in PV))
            if single:
                for name in BESS[1:]:
                    self.o[name].outserv=1
                    self.o["SW_LINE_"+name].on_off=0
                for old in self.state.secondary.values():old.outserv=1
            for ldf in [self.state.ldf,*self.shc.GetContents("*.ComLdf",1)]:
                ldf.iopt_at=ldf.iopt_asht=0
            for typ,key in [("TR_MAIN_I","tap_pos"),("TR_MAIN_II","tap_pos"),("CAP_LOAD_I","shunt_steps"),("CAP_LOAD_II","shunt_steps")]:
                v=self.anchors.get((section,typ,key))
                if v is not None:
                    self.o[typ].SetAttribute("nntap" if key=="tap_pos" else "ncapa",int(v))
        for name in BESS+PV:
            g=self.o[name]
            u=g.bus1.GetParent().uknom
            limit=(pcs or 1.5) if name in BESS else 1.2
            for attr in ("Ikss3PF","Ikss2PF","Ikss1PF"):
                g.SetAttribute(attr,limit*g.sgn/(math.sqrt(3)*u))
            g.imax=limit
            g.r2iec,g.x2iec=self.z2[name]
        terminal_temperature=20. if point!="iec_max" else 250.
        for line in [*(self.o[r["line_id"]] for r in self.state.tables["line"]),*self.feeder_lines.values()]:
            line.typ_id.SetAttribute(self.ctx.iface.v("build.fields.TypLne.end_temperature"),terminal_temperature)
        self.energized={n:(not self.o[n].outserv) for n in BESS+PV+["GEN_A","GEN_B","GRID_35_MINE","GRID_35_NEW"]}
        return event
    def solve(self,method):
        ok=self.state.solve()
        if method=="complete" and self.current_mode=="M21" and ok:
            for key,load in self.motor_loads.items():
                motor=self.o["MOTOR_"+key]
                p=value(motor,"m:P:bus1")
                q=value(motor,"m:Q:bus1")
                dispatch=max(0., -float(self.sections[self.current_section]["MOTOR_"+key+"_p_mw"]))
                if motor.outserv or not dispatch:continue
                load.plini=abs(p) if p is not None else dispatch
                cos=float(self.state.rows["motor"]["MOTOR_"+key]["cos_phi"])
                load.qlini=abs(q) if q is not None else load.plini*math.tan(math.acos(cos))
                load.outserv=0
                motor.outserv=1
            ok=self.state.solve()
        return ok
    def configure(self,point,loc,fault,protect=False,resistance=0.):
        native=native_settings(self.ctx,"pkg4")
        opts=dict(native["point_options"])
        complete=not point.startswith("iec")
        if complete:
            opts.update(self.ctx.opt("short_circuit.method_complete"))
            opts.update(ildfinit=1,iiterMethod=1,cfac_full=1,iopt_cur=0)
        else:
            for key in ("method_iec","iec_edition_2016","kappa_method_c"):
                opts.update(self.ctx.opt("short_circuit."+key))
            opts.update(self.ctx.opt("short_circuit.case_"+point[4:]))
        opts.update(iopt_shc=FAULTS[fault],shcobj=self.target(loc),iopt_prot=int(protect), Rf=resistance, iopt_brc=0)
        for key,item in opts.items():write(self.shc,key,item)
    def target(self,location):
        if location in FEEDERS:return self.feeder_terms[location]
        if location in BUSES:return self.o[BUSES[location]]
        return self.st_nodes[("0.95","0.50","0.05").index(location)]
    def relay_measurements(self,fault):
        balanced=fault=="3PH"
        result={}
        def read_branch(prefix,branch,side):
            base=":"+side if side else ""
            i=[value(branch,"m:Ikss"+base+":"+p) for p in PHASES] if not balanced else [value(branch,"m:Ikss"+base)]*3
            angles=[value(branch,"m:phii"+base+":"+p) for p in PHASES] if not balanced else [value(branch,"m:phii"+base)]
            for p,val in zip(PHASES,i):result[prefix+"_i"+p+"_ka"]=val
            for p,val in zip(PHASES,angles):result[prefix+"_ang"+p+"_deg"]=val
            result[prefix+"_max_ka"]=max(i) if all(v is not None for v in i) else None
            result[prefix+"_3i0_ka"]=0. if balanced else value(branch,"m:I0x3"+base)
        def read_bus(prefix,bus):
            for key,q in (("u1","m:u" if balanced else "m:u1"),("u2",None if balanced else "m:u2"),("u0",None if balanced else "m:u0")):
                result[prefix+"_"+key+"_pu"]=0. if q is None else value(bus,q)
            if balanced:
                for phase in ("AB","BC","CA"):result[prefix+"_u"+phase+"_pu"]=value(bus,"m:u")
                return
            mag=[value(bus,"m:u:"+p) for p in PHASES]
            angle=[value(bus,"m:phiu:"+p) for p in PHASES]
            for p,i,a in zip(PHASES,mag,angle):
                result[prefix+"_u"+p+"_pu"]=i
                result[prefix+"_phi"+p+"_deg"]=a
            if all(v is not None for v in mag+angle):
                u=[v*complex(math.cos(math.radians(a)),math.sin(math.radians(a))) for v,a in zip(mag,angle)]
                for key,k,j in (("AB",0,1),("BC",1,2),("CA",2,0)):
                    result[prefix+"_u"+key+"_pu"]=abs(u[k]-u[j])/math.sqrt(3)
        for name,line in self.feeder_lines.items():
            read_branch(name,line,"bus1")
        read_branch("station_load",self.st_lines[0],"bus1")
        read_branch("station_new",self.st_lines[-1],"bus2")
        read_branch("tr_I_lv",self.o["TR_MAIN_I"],"buslv")
        read_branch("tr_II_lv",self.o["TR_MAIN_II"],"buslv")
        read_branch("tie10",self.o["SW_TIE_LOAD_10"],"bus1")
        for loc,bus in BUSES.items():read_bus(loc,self.o[bus])
        for n in BESS:
            if self.energized[n]:
                g=self.o[n]
                read_bus(n,g.bus1.GetParent())
                vals=[value(g,"m:Ikss:bus1"+(":"+p if not balanced else "")) for p in PHASES]
                result[n+"_i_max_pu"]=max(vals)/(g.sgn/(math.sqrt(3)*g.bus1.GetParent().uknom)) if all(v is not None for v in vals) else None
        return result

def observations(app,pf,bank,brief):
    out=app.GetOutputWindow()
    result,logs=[],[]
    sections_island=[r["section_id"] for r in bank.sections.values() if r["state"]=="I" and not any(float(r[g+"_p_mw"]) for g in ("GEN_A","GEN_B"))]
    batches=[(mode,"S003",kind,None,False) for mode in IEC for kind in ("iec_max","iec_min","complete")]
    batches.extend(("M21",section,"complete",limit,single) for section in sections_island for limit in (1.5,1.1)
                   for single in ((False,True) if section=="S006" else (False,)))
    if brief:batches=[batches[0],batches[1],batches[2],("M21","S006","complete",1.5,False),("M21","S006","complete",1.5,True)]
    for mode,section,method,limit,single in batches:
        event=bank.prepare(mode,section,method,limit,single)
        ldf_ok=bank.solve(method)
        ldf=dict(bank.state.last)
        prefault={n:[value(bank.o[n],"m:P:bus1"),value(bank.o[n],"m:Q:bus1")] for n in BESS if bank.energized[n]}
        max_s=max([math.hypot(*pq)/bank.o[n].sgn for n,pq in prefault.items() if None not in pq] or [0.])
        print(mode,section,method,limit,single,ldf_ok,round(max_s,4),flush=True)
        locations=(*FEEDERS,*STATION) if not brief else (FEEDERS[0],"0.50","LOAD35")
        for loc in locations:
            for fault in FAULTS:
                bank.configure(method,loc,fault)
                out.Clear()
                rc=bank.shc.Execute()
                valid=app.IsShcValid()
                warns=list(out.GetContent(pf.OutputWindow.MessageType.Warn) or [])
                errors=list(out.GetContent(pf.OutputWindow.MessageType.Error) or [])
                target=bank.target(loc)
                key=dict(mode=mode,section=section,event=event,method=method,pcs_limit=limit,bess_count=1 if single else 4,location=loc,
                    zone=("feeder" if loc in FEEDERS else "external" if loc in BUSES else "internal"),fault=fault)
                rec=dict(**key,
                    valid=int(not rc and valid and not errors),ldf_valid=int(ldf_ok),warnings=len(warns),errors=len(errors),rc=rc,
                    max_bess_prefault_pu=max_s)
                logs.append(dict(**key,warnings=warns,errors=errors,lf=ldf,active=bank.energized,prefault_bess_p_q=prefault,
                    target=target.GetFullName()))
                if not rc and valid and not errors:
                    if loc in FEEDERS:
                        rec["feeder_pu_u1"]=value(bank.o["BUS_LOAD_10_I"],"m:u1" if fault!="3PH" else "m:u")
                    if bank.native_points==0:
                        save(HERE/"native_model_probe.json",dict(
                            caps={s:attributes(c) for s,c in bank.earth_caps.items()},
                            line_type=attributes(bank.feeder_lines[FEEDERS[0]].typ_id),
                            commands=attributes(bank.shc),
                            trace=attributes(app.GetFromStudyCase("ComShctrace")),
                            station=bank.st_end.loc_name,
                            breaker={tag:[ob.bus1.GetParent().loc_name,ob.bus2.GetParent().loc_name] for tag,ob in bank.breakers.items()}))
                    rec.update(bank.relay_measurements(fault))
                    rec["fault_current_ka"]=value(target,"m:Ikss") if fault=="3PH" else max((value(target,"m:Ikss:"+p) or 0.) for p in PHASES)
                    rec["fault_residual_ka"]=0. if fault=="3PH" else value(target,"m:I0x3")
                    if bank.native_points==0 or (mode=="M21" and section=="S006" and method=="complete" and loc in FEEDERS):
                        fn=f'attrs_{mode}_{fault}.json'
                        if not (HERE/fn).exists():
                            save(HERE/fn,{o.loc_name:attributes(o) for o in (target,bank.o["BUS_LOAD_10_I"],bank.feeder_lines[FEEDERS[0]],bank.st_lines[-1],bank.shc)})
                    bank.native_points+=1
                result.append(rec)
        write_table(HERE/("t1_pf_trial.csv" if brief else "t1_pf_faults.csv"),result)
        save(HERE/("t1_trial_log.json" if brief else "t1_pf_log.json"),logs)
    return result

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    before=sha(SOURCE)
    with os.add_dll_directory(str(PF)):
        os.environ["PATH"]=str(PF)+os.pathsep+os.environ["PATH"]
        app,pf=engine(Path(tempfile.mkdtemp(prefix="T4_Module_Scan_")).resolve())
        bank=FaultBank(app)
        observations(app,pf,bank,"--trial" in sys.argv)
    assert sha(SOURCE)==before
if __name__=="__main__":
    main()
