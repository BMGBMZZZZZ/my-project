"""M21 CT-location measurements screening and historical feeder load currents."""
import csv
import json
import sys
from pathlib import Path
from types import MethodType

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"k4"))
import run_k4 as k
import numpy as np

ROOT=HERE.parents[2]/"TR4_T4_my-project/docs/study/results"
HAND=ROOT/"pf_handover/T4"
PF=ROOT/"pf_exports/T4"
IBASE=100/(np.sqrt(3)*35)


def split_line(net,a):
    """Replace circuit I by two pi elements; a is distance from renewable station."""
    net.names=k.BUSES+["LINE_I_INTERNAL"]
    for key,z,b in [("y1",net.station_z,net.station_shunt),("y2",net.station_z,net.station_shunt),
                    ("y0",net.station_z0,net.station_shunt0)]:
        y=np.pad(getattr(net,key),((0,1),(0,1)))
        k.stamp(y,4,5,-z)
        y[4,4]-=b
        y[5,5]-=b
        for i,j,frac in ((4,8,a),(8,5,1-a)):
            k.stamp(y,i,j,z*frac)
            y[i,i]+=b*frac
            y[j,j]+=b*frac
        setattr(net,key,y)
    def zero(self,f,c10_nf,ground10):
        nodes=[1,3,4,5,8]
        jj=nodes.index(f)
        return 1/np.linalg.inv(self.y0[np.ix_(nodes,nodes)])[jj,jj]
    net.zero_admittance=MethodType(zero,net)


def measurements(net,ans,f,a,fault):
    n=len(net.y1)
    u0=np.zeros(n,complex)
    nodes=[1,3,4,5]+([8] if a is not None else [])
    if f in nodes:
        j=nodes.index(f)
        zcol=np.linalg.inv(net.y0[np.ix_(nodes,nodes)])[:,j]
        u0[nodes]=ans[2*n]*zcol/zcol[j]
    ph=np.column_stack([ans[:n],ans[n:2*n],u0])
    z=np.array([net.station_z,net.station_z,net.station_z0])
    b=np.array([net.station_shunt,net.station_shunt,net.station_shunt0])
    def terminal(i,j,dist):
        return (ph[i]-ph[j])/(dist*z)+ph[i]*b*dist
    if a is None:
        left,right=terminal(4,5,1),terminal(5,4,1)
        charging=(ph[4]+ph[5])*b
        internal_fault=np.zeros(3)
    else:
        left,right=terminal(4,8,a),terminal(5,8,1-a)
        charging=b*(ph[4]*a+ph[8]+ph[5]*(1-a))
        internal_fault=np.array(k.FAULTS[fault]).T@ans[2*n+1:]
    ileft,iright=k.T@left*IBASE,k.T@right*IBASE
    residual=max(abs((k.T@(left+right-charging)-internal_fault)*IBASE))
    return dict(new_end_max_phase_ka=max(abs(ileft)),load_end_max_phase_ka=max(abs(iright)),
                max_abs_phase_idiff_ka=max(abs(ileft+iright)),max_phase_restraint_half_sum_ka=max((abs(ileft)+abs(iright))/2),
                new_end_3i0_ka=abs(sum(ileft)),load_end_3i0_ka=abs(sum(iright)),branch_kcl_error_ka=residual)


def main():
    data={name:k.rows(HAND/"build"/(name+".csv")) for name in ["load","motor","line","transformer","static_generator","earthing_transformer","shunt"]}
    secs=[r for r in k.rows(HAND/"sections.csv") if r["state"]=="I" and not any(float(r[g+"_p_mw"]) for g in ["GEN_A","GEN_B"])]
    ctrl_rows=[r for r in k.rows(PF/"pkg2_controls.csv") if r["mode_id"]=="T4-M21" and r["event_id"]=="NONE"]
    vm_rows=[r for r in k.rows(PF/"pkg2_bus.csv") if r["mode_id"]=="T4-M21" and r["event_id"]=="NONE" and r["vm_pu"]!="NA"]
    trials,load_current=[],[]
    for sec in secs:
        sid=sec["section_id"]
        vm={r["bus_id"]:float(r["vm_pu"]) for r in vm_rows if r["section_id"]==sid}
        ctrl={r["element_id"]:float(r["value"]) for r in ctrl_rows if r["section_id"]==sid}
        for loc in ["NEW35","LOAD35","LOAD10_I","LOAD10_II",0.05,0.50,0.95]:
            net=k.Circuit(data,sec,vm,ctrl)
            a=loc if isinstance(loc,float) else None
            if a is not None:
                split_line(net,a)
            bus="LINE_I_INTERNAL" if a is not None else loc
            f=getattr(net,"names",k.BUSES).index(bus)
            for fault in k.FAULTS:
                for stage,kb,kp in (("short",1.5,1.2),("sustained",1.1,1.1)):
                    for neg in (0,0.5):
                        captured=[]
                        res=k.solve_fault(net,bus,fault,stage,neg,0.1,kb,kp,13/(np.sqrt(3)*10000*2*np.pi*50)*1e9,
                                          observe=captured.append)
                        measured=measurements(net,captured[0],f,a,fault)
                        trials.append(dict(section=sid,zone="internal" if a is not None else "external",location=loc,
                                           fault=fault,stage=stage,neg_strategy=res["neg_strategy"],**measured))
        add_load(load_current,sec,vm,data["load"],"M21_section",sid)
    voltages={}
    for r in k.rows(PF/"pkg3_hourly_bus.csv"):
        if r["bus_id"] in ("BUS_LOAD_10_I","BUS_LOAD_10_II"):
            voltages.setdefault(r["hour"],{})[r["bus_id"]]=float(r["vm_pu"])
    for r in k.rows(HAND/"hourly/element_p_y0001.csv"):
        assert r["mode_id"]=="T4-M19"
        add_load(load_current,r,voltages[r["hour"]],data["load"],"M19_hour",r["hour"])
    extrema=[]
    for m in ("M19_hour","M21_section"):
        for feeder in data["load"]:
            ids=[r for r in load_current if r["domain"]==m and r["feeder"]==feeder["load_id"]]
            r=max(ids,key=lambda r:r["phase_current_a"])
            extrema.append(dict(**r,n_points=len(ids)))
    windows=[]
    for stage in ("short","sustained"):
        for strat in ("suppress","admittance_0.5"):
            for group,ft in {"phase":("3PH","LL","LLG"),"earth":("LG",)}.items():
                for key in ("new_end_max_phase_ka","load_end_max_phase_ka","max_abs_phase_idiff_ka"):
                    sub=[r for r in trials if r["stage"]==stage and r["neg_strategy"]==strat and r["fault"] in ft]
                    ext=max([r for r in sub if r["zone"]=="external"],key=lambda r:r[key])
                    inn=min([r for r in sub if r["zone"]=="internal"],key=lambda r:r[key])
                    windows.append(dict(stage=stage,neg_strategy=strat,fault_group=group,quantity=key,
                        external_max_ka=ext[key],external_case=f'{ext["section"]}/{ext["location"]}/{ext["fault"]}',
                        internal_min_ka=inn[key],internal_case=f'{inn["section"]}/{inn["location"]}/{inn["fault"]}',
                        raw_internal_to_external=inn[key]/ext[key],
                        unity_separation="yes" if inn[key]>ext[key] else "no"))
    k.save(HERE/"station_line_measurements.csv",trials)
    k.save(HERE/"station_line_screen.csv",windows)
    k.save(HERE/"feeder_load_max.csv",extrema)
    v=dict(n_station_line=len(trials),n_prefault_feeder_currents=len(load_current),n_window_rows=len(windows),
           max_branch_kcl_error_ka=max(r["branch_kcl_error_ka"] for r in trials))
    assert len(trials)==896 and len(load_current)==35072 and v["max_branch_kcl_error_ka"]<1e-7
    (HERE/"verification.json").write_text(json.dumps(v,indent=2),encoding="utf-8")
    print(v)


def add_load(out,row,vm,loads,domain,sid):
    for r in loads:
        p=abs(float(row[r["load_id"]+"_p_mw"]))
        q=p*float(r["q_rated_mvar"])/float(r["p_rated_mw"])
        u=vm[r["bus"]]
        out.append(dict(domain=domain,key=sid,feeder=r["load_id"],bus=r["bus"],p_mw=p,q_mvar=q,vm_pu=u,
                        phase_current_a=np.hypot(p,q)*1000/(np.sqrt(3)*10*u)))


if __name__=="__main__":
    main()
