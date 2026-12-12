"""Re-solve K4 island cases using a full coupled ABC nodal system and gain bracketing."""
import hashlib
import json
import math
import os
from pathlib import Path
import sys

OUT = Path(__file__).resolve().parent
CARDS = OUT.parents[1]/"tr4_v03_20261211/t4_module_cards"
sys.path.insert(0, str(CARDS))
from k4_island import C10_NF, EXPORTS, HAND, STATION_POINTS, feeder_network, k, station_network, write_csv

import numpy as np
from scipy.optimize import brentq, root, least_squares

ABC = np.array([[1,1,1],
                [np.exp(-2j*np.pi/3),np.exp(2j*np.pi/3),1],
                [np.exp(2j*np.pi/3),np.exp(-2j*np.pi/3),1]])
SEQ = ABC.conj().T/3
BOUNDARY = {"3PH":[[1,-1,0],[0,1,-1]],"LL":[[0,1,-1]],
            "LLG":[[0,1,0],[0,0,1]],"LG":[[1,0,0]]}

def phase_matrix(top):
    size=len(top.names)
    zero=top.y0.copy()
    # A completely isolated zero-sequence coordinate has no applied source.
    # A unit pivot fixes its arbitrary zero-sequence reference to zero.
    for idx in range(size):
        if not np.any(abs(zero[idx,:])>1e-13):
            zero[idx,idx]=1.
    return sum(np.kron(y,np.outer(ABC[:,p],SEQ[p,:])) for p,y in enumerate((top.y1,top.y2,zero)))

def solve(top, y, node, fault, limit, negative_gain):
    n=len(top.names)*3
    j=top.names.index(node)
    b=np.zeros((len(BOUNDARY[fault]),n),complex)
    b[:,3*j:3*j+3]=BOUNDARY[fault]
    fixed=np.block([[y,b.T],[b,np.zeros((len(b),len(b)))]]).astype(complex)
    bess=slice(3*k.BESS,3*k.BESS+3)
    pv=slice(3*k.PV,3*k.PV+3)
    x_virtual=.10
    adm=np.array([top.bess_sn/(1j*x_virtual),negative_gain*top.bess_sn/(1j*x_virtual),0.])
    emf=top.voltage[k.BESS]+top.ib_pre/adm[0]
    pv_prefault=top.voltage[k.PV]
    pv_phase=pv_prefault/abs(pv_prefault)
    pv_limit=1.2*top.pv_sn
    bess_limit=limit*top.bess_sn
    def calc_gain(gain):
        lhs=fixed.copy()
        lhs[bess,bess]+=gain*ABC@np.diag(adm)@SEQ
        rhs=np.zeros(len(lhs),complex)
        injection_pv=np.zeros(len(lhs),complex)
        rhs[bess]=gain*adm[0]*emf*ABC[:,0]
        injection_pv[pv]=ABC[:,0]
        steady, response=np.linalg.solve(lhs,np.stack([rhs,injection_pv],axis=1)).T
        def pv_control(x):
            i=complex(*x)
            vabs=abs((SEQ@(steady+response*i)[pv])[0])
            iq=np.clip(2*(abs(pv_prefault)-vabs)*top.pv_sn,0.,pv_limit)
            ip=min(top.pv_p/max(.01,vabs),math.sqrt(max(0.,pv_limit*pv_limit-iq*iq)))
            err=i-pv_phase*complex(ip,-iq)
            return np.array((err.real,err.imag))
        ip=0j
        residual=0.
        if top.pv_p:
            trial=root(pv_control,[top.pv_p,0.],tol=1e-10)
            residual=max(abs(pv_control(trial.x)))
            if residual>1e-8:
                trial=least_squares(pv_control,trial.x,xtol=1e-13,ftol=1e-13,gtol=1e-13)
                residual=max(abs(pv_control(trial.x)))
            assert residual<1e-8, (top.sec,node,"PV control",residual)
            ip=complex(*trial.x)
        ans=steady+response*ip
        v1,v2,v0=SEQ@ans[bess]
        curr=ABC@(gain*adm*np.array([emf-v1,-v2,-v0]))
        injected=rhs*0
        injected[bess]=curr
        injected[pv]=ip*ABC[:,0]
        mismatch=max(abs(fixed@ans-injected))
        return max(abs(curr)),ans,mismatch,residual
    peak,ans,mismatch,pv_mismatch=calc_gain(1.)
    if peak>bess_limit+1e-10:
        gain=brentq(lambda gain:calc_gain(gain)[0]-bess_limit,0.,1.,xtol=1e-13)
        peak,ans,mismatch,pv_mismatch=calc_gain(gain)
    else:
        gain=1.
    kv=10 if node.startswith(("F_I_","LOAD10_")) else 35
    primary=b[:,3*j:3*j+3].T@ans[n:]*k.BASE/(np.sqrt(3)*kv)
    volts=dict(zip(top.names,ans[:n].reshape(-1,3)))
    return (primary,volts,float(peak/top.bess_sn),float(gain),float(mismatch),float(pv_mismatch))

def line_phases(volts, first, last, z, half_shunt, kv):
    currents=(SEQ@(volts[first]-volts[last]))/z+half_shunt*(SEQ@volts[first])
    return (ABC@currents)*k.BASE/(np.sqrt(3)*kv)

def associations():
    source={}
    for domain, filename in (("feeder","k4_island_feeders.csv"),("station","k4_island_station_line.csv")):
        for line,row in enumerate(k.rows(CARDS/filename),2):
            key=(domain,row["section"],int(row["bess_count"]),row["location"],row["fault"],
                     float(row["pcs_limit_pu"]),.5 if row["neg_strategy"]=="admittance_0.5" else 0.)
            assert key not in source
            source[key]=(line,row)
    return source

def check(top,y,domain,section,count,loc,node,length,sample,source,output):
    for fault in BOUNDARY:
        for limit in (1.5,1.1):
            for neg in (.5,0.):
                line,ref=source[(domain,section,count,loc,fault,limit,neg)]
                result=dict(domain=domain,section=section,bess_count=count,location=loc,fault=fault,
                            pcs_limit_pu=limit,negative_gain=neg,k4_source_line=line,
                            valid=False,reference_valid=ref["valid"],phase_fault_max_ka=None,
                            k4_fault_max_ka=None,fault_phase_delta_max_ka=None,
                            pcs_cap_measured_pu=None,pcs_gain=None,max_branch_current_delta_ka=None,
                            kcl_and_boundary_residual_pu=None,pv_current_control_residual_pu=None,error="")
                try:
                    current,v,bess,gain,mismatch,pv=solve(top,y,node,fault,limit,neg)
                    fault_errors=[abs(abs(x)-float(ref[p])) for x,p in zip(current,("ia_ka","ib_ka","ic_ka"))]
                    if domain=="feeder":
                        z,c=wiring(sample,10,1.)
                        branch={"feeder_i":line_phases(v,"LOAD10_I",node,z,c,10)}
                    elif length is None:
                        z,c=wiring(sample,35,1.)
                        branch={label:line_phases(v,a,b,z,c,35)
                                for label,a,b in (("new_end_i","NEW35","LOAD35"),("load_end_i","LOAD35","NEW35"))}
                    else:
                        z1,c1=wiring(sample,35,length)
                        z2,c2=wiring(sample,35,1-length)
                        branch={"new_end_i":line_phases(v,"NEW35",node,z1,c1,35),
                                "load_end_i":line_phases(v,"LOAD35",node,z2,c2,35)}
                    branch_errors=[abs(abs(x)-float(ref[key+"_"+p+"_ka"])) for key,arr in branch.items()
                                   for x,p in zip(arr,"abc")]
                    result.update(valid=(mismatch<2e-7 and bess<=limit+1e-7 and max(fault_errors+branch_errors)<1e-6),
                                  phase_fault_max_ka=float(max(abs(current))),
                                  k4_fault_max_ka=max(float(ref[p]) for p in ("ia_ka","ib_ka","ic_ka")),
                                  fault_phase_delta_max_ka=float(max(fault_errors)),
                                  pcs_cap_measured_pu=bess,pcs_gain=gain,
                                  max_branch_current_delta_ka=float(max(branch_errors)),kcl_and_boundary_residual_pu=mismatch,
                                  pv_current_control_residual_pu=pv)
                except (ValueError,np.linalg.LinAlgError,AssertionError) as err:
                    result["error"]=str(err)
                output.append(result)

def wiring(row, kv, length):
    zb=kv**2/k.BASE
    z1=complex(float(row["r_ohm_per_km"]),float(row["x_ohm_per_km"]))*length/zb
    z0=complex(float(row["r0_ohm_per_km"]),float(row["x0_ohm_per_km"]))*length/zb
    caps=[float(row[f"{p}_nf_per_km"]) for p in ("c","c","c0")]
    return np.array([z1,z1,z0]),1j*math.pi*50*zb*length*1e-9*np.array(caps)

def native_compare(out):
    # The manufacturer control settings are not replaced by a fitted PF impedance.
    # Only common keys are joined and differing model assumptions remain visible.
    all_pf=k.rows(CARDS/"t1_pf_faults.csv")
    raw={}
    for line,row in enumerate(all_pf,2):
        if row["mode"]=="M21" and row["method"]=="complete":
            key=(row["section"],int(row["bess_count"]),row["location"],row["fault"],float(row["pcs_limit"]))
            raw[key]=(line,row)
    loc_map={"F_I_IMPORTANT":"LOAD_I_IMPORTANT","F_I_GENERAL":"LOAD_I_GENERAL",
             "LINE_I_05":"0.05","LINE_I_50":"0.50","LINE_I_95":"0.95"}
    rows=[]
    for rec in out:
        if rec["negative_gain"]!=.5 or not rec["valid"]:
            continue
        key=(rec["section"],rec["bess_count"],loc_map.get(rec["location"],rec["location"]),rec["fault"],rec["pcs_limit_pu"])
        line,pf=raw[key]
        current=float(pf["fault_current_ka"]) if pf["fault_current_ka"] else None
        cmp=rec["phase_fault_max_ka"]
        rows.append(dict(**rec,pf_source_line=line,pf_max_fault_ka=current,
                         pf_peak_pcs_phase_pu=max((float(pf[f"BESS_{p}_i_max_pu"]) for p in "ABCD"
                                                  if pf.get(f"BESS_{p}_i_max_pu")),default=None),
                         pf_valid=pf["valid"],pf_prefault_valid=pf["ldf_valid"],pf_warning_count=pf["warnings"],
                         pf_prefault_bess_pu=pf["max_bess_prefault_pu"],
                         signed_pf_minus_abc_ka=current-cmp if current is not None else None))
    return rows

def main():
    data={tag:k.rows(HAND/"build"/(tag+".csv")) for tag in
          ("load","motor","line","transformer","static_generator","earthing_transformer","shunt")}
    sample=next(row for row in data["line"] if row["line_id"]=="LINE_STATION_I")
    sources=associations()
    selected=[row for row in k.rows(HAND/"sections.csv") if row["state"]=="I"
              and all(not float(row[f"{g}_p_mw"]) for g in ("GEN_A","GEN_B"))]
    def prefault(name,value):
        return [r for r in k.rows(EXPORTS/name) if r["mode_id"]=="T4-M21" and r["event_id"]=="NONE" and r[value]!="NA"]
    controls=prefault("pkg2_controls.csv","value")
    anchors=prefault("pkg2_bus.csv","vm_pu")
    rows=[]
    disconnected={"BESS_B","BESS_C","BESS_D"}
    for section in selected:
        name=section["section_id"]
        ctl={r["element_id"]:float(r["value"]) for r in controls if r["section_id"]==name}
        vm={r["bus_id"]:float(r["vm_pu"]) for r in anchors if r["section_id"]==name}
        for count in ((4,1) if name=="S006" else (4,)):
            reduced=data if count==4 else {**data,**{
                key:[r for r in data[key] if r[field].removeprefix(prefix) not in disconnected]
                for key,field,prefix in (("line","line_id","LINE_"),("transformer","tr_id","TR_"),
                                         ("static_generator","sgen_id",""))}}
            base=k.Circuit(reduced,section,vm,ctl)
            feeder,_=feeder_network(base,reduced,section,sample)
            yf=phase_matrix(feeder)
            for node in ("F_I_IMPORTANT","F_I_GENERAL"):
                check(feeder,yf,"feeder",name,count,node,node,None,sample,sources,rows)
            for alias,length in STATION_POINTS:
                net=station_network(base,length,sample)
                check(net,phase_matrix(net),"station",name,count,alias,"LINE_I_INTERNAL" if length else alias,
                      length,sample,sources,rows)
            print(f"{name} BESS {count} total {len(rows)} matched {sum(r['valid'] for r in rows)}",flush=True)
    write_csv(OUT/"abc_crosscheck.csv",rows)
    pf=native_compare(rows)
    write_csv(OUT/"abc_pf_model_comparison.csv",pf)
    ok=[r for r in rows if r["valid"]]
    summary=dict(cases=len(rows),conforming=len(ok),fault_current_error_ka=max(r["fault_phase_delta_max_ka"] for r in ok),
                 branch_current_error_ka=max(r["max_branch_current_delta_ka"] for r in ok),
                 maximum_terminal_kcl_fault_boundary_error_pu=max(r["kcl_and_boundary_residual_pu"] for r in ok),
                 cross_model_pairs=len(pf),native_warning_cases=sum(bool(int(r["pf_warning_count"])) for r in pf),
                 matched_inputs_sha256={file:hashlib.sha256((CARDS/file).read_bytes()).hexdigest() for file in
                    ("k4_island_feeders.csv","k4_island_station_line.csv","t1_pf_faults.csv")})
    (OUT/"abc_summary.json").write_text(json.dumps(summary,indent=2)+"\n",encoding="utf-8")
    print(summary,flush=True)
    assert len(rows)==len(sources) and len(ok)==len(rows)

if __name__=="__main__":
    main()
