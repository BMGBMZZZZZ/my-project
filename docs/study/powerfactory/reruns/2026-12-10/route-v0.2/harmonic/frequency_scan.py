"""T4 grid-connected driving point frequency scan. Impedances are per phase."""
import argparse
import csv
import gzip
import hashlib
import json
import os
from pathlib import Path

os.environ["OPENBLAS_NUM_THREADS"]="1"
os.environ["MKL_NUM_THREADS"]="1"
import numpy as np
from scipy.signal import find_peaks

HERE=Path(__file__).resolve().parent
BASE=100.0
BUSES=["BESS_LV","BESS_HV","PV_LV","PV_HV","NEW35","LOAD35","LOAD10_I","LOAD10_II"]
SITES=BUSES[4:]
KV=np.array([0.69,35,0.8,35,35,35,10,10])
SPECTRAL=(5,7,11,13,17,19,23,25)


def index(bus):
    if "BESS" in bus or "PV" in bus:
        return BUSES.index(bus.split("_")[1]+"_"+bus.split("_")[-1])
    if "_35_" in bus:
        return 4 if "NEW" in bus else 5
    return 6 if bus.endswith("_I") else 7


def read(path):
    with path.open(encoding="utf-8-sig",newline="") as stream:
        return list(csv.DictReader(stream))


def save(path,table):
    opener=gzip.open if path.suffix==".gz" else open
    with opener(path,"wt",encoding="utf-8-sig",newline="") as stream:
        writer=csv.DictWriter(stream,fieldnames=list(table[0]))
        writer.writeheader()
        writer.writerows(table)


def stamp(y,i,j,admittance,ratio=1.0):
    y[:,i,i]+=admittance/abs(ratio)**2
    y[:,i,j]-=admittance/np.conj(ratio)
    y[:,j,i]-=admittance/ratio
    y[:,j,j]+=admittance


class Model:
    def __init__(self,repo):
        root=repo/"docs/study/results"
        hand=root/"pf_handover/T4"
        exports=root/"pf_exports/T4"
        paths={k:hand/"build"/(k+".csv") for k in ("line","transformer","load","motor","static_generator","external_grid","shunt")}
        paths.update(modes=hand/"modes.csv",hour=hand/"hourly/element_p_y0001.csv",
                     controls=exports/"pkg3_hourly_controls.csv", bus=exports/"pkg3_hourly_bus.csv")
        self.hashes={p.relative_to(repo).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in paths.values()}
        self.data={k:read(p) for k,p in paths.items() if k not in ["controls","bus"]}
        controls=read(paths["controls"])
        self.taps={int(r["hour"]):{} for r in controls if r["hour"] in ("0","443")}
        self.bank_state={h:[] for h in self.taps}
        self.vm={h:{} for h in self.taps}
        for r in controls:
            if r["hour"] not in ("0","443"):
                continue
            hour=int(r["hour"])
            if r["quantity"]=="steps" and int(r["value"]):
                self.bank_state[hour].append(r["element_id"])
            if r["quantity"]=="tap_pos":
                self.taps[hour][r["element_id"]]=float(r["value"])
        for r in read(paths["bus"]):
            if r["hour"] in ("0","443") and r["vm_pu"]!="NA":
                self.vm[int(r["hour"])][r["bus_id"]]=float(r["vm_pu"])
        self.hours={int(r["hour"]):r for r in self.data["hour"] if r["hour"] in ("0","443")}
        self.caps={r["cap_id"]:r for r in self.data["shunt"]}
        assert len(self.bank_state[443])==4 and not self.bank_state[0]

    def solve(self,c,h):
        n=len(h)
        y=np.zeros((n,len(BUSES),len(BUSES)),complex)
        sqrt_h=np.sqrt(h)
        for r in self.data["line"]:
            i,j=index(r["from_bus"]),index(r["to_bus"])
            km,cnt=float(r["length_km"]),float(r["parallel"])
            z=(sqrt_h*float(r["r_ohm_per_km"])+1j*h*float(r["x_ohm_per_km"]))*km/cnt/(35**2/BASE)
            stamp(y,i,j,1/z)
            b=1j*np.pi*50*h*float(r["c_nf_per_km"])*1e-9*km*cnt*(35**2/BASE)
            y[:,i,i]+=b
            y[:,j,j]+=b
        hour=c["hour"]
        for r in self.data["transformer"]:
            i,j=index(r["hv_bus"]),index(r["lv_bus"])
            rr,zz=[float(r[key])*BASE/(100*float(r["sn_mva"])) for key in ("ukr_percent","uk_percent")]
            z=rr*sqrt_h+1j*np.sqrt(zz**2-rr**2)*h
            tap=self.taps[hour][r["tr_id"]]*float(r["tap_step_percent"])/100 if r["oltc"]=="1" else 0.0
            # All passive loads are balanced shunts. Fixed phase gauges therefore
            # preserve driving-point magnitudes and single-injection branch-current magnitudes.
            stamp(y,i,j,1/z,1+tap)
        mode=next(r for r in self.data["modes"] if r["mode_id"]==c["mode"])
        assert all(mode[k]=="1" for k in ("SW_TIE_NEW_35","SW_TIE_LOAD_35")) and mode["SW_TIE_LOAD_10"]=="0"
        grid=next(r for r in self.data["external_grid"] if mode[r["pcc_switch"]]=="1")
        gi=index(grid["pcc_bus"])
        sk=float(grid["s_sc_"+c["grid"]+"_mva"])
        xr=float(grid["x_over_r_"+c["grid"]])
        r1=(BASE/sk)/np.sqrt(1+xr**2)
        y[:,gi,gi]+=1/(r1*(sqrt_h+1j*h*xr))
        for r in self.data["load"]+self.data["motor"]:
            motor="motor_id" in r
            oid=r["motor_id"] if motor else r["load_id"]
            bus=r["bus"]
            p=-float(self.hours[hour][oid+"_p_mw"])
            q=p*(np.tan(np.arccos(float(r["cos_phi"]))) if motor else float(r["q_rated_mvar"])/float(r["p_rated_mw"]))
            y[:,index(bus),index(bus)]+=c["damping"]*(p-1j*q/h)/(BASE*self.vm[hour][bus]**2)
        for i in (6,7):
            y[:,i,i]+=1j*h*2*np.pi*50*c["c10_nf"]*1e-9*KV[i]**2/BASE
        if c["converter"]=="passive_LCL":
            for r in self.data["static_generator"]:
                i=index(r["bus"])
                z_inv=0.01*sqrt_h+1j*h*0.10
                z_filter=0.10-1j/(0.04*h)
                z_out=0.005*sqrt_h+1j*0.05*h+z_filter*z_inv/(z_filter+z_inv)
                y[:,i,i]+=(float(r["sn_mva"])/BASE)/z_out
        branches={}
        for name in c["cap_ids"]:
            r=self.caps[name]
            i=index(r["bus"])
            # Net reactive injection is 5 Mvar at h=1 for each reactor rate.
            xc=BASE/float(r["q_rated_mvar"])/(1-c["reactor"])
            xl=xc*c["reactor"]
            z=xc*0.002*sqrt_h+1j*(h*xl-xc/h)
            adm=1/z
            y[:,i,i]+=adm
            branches[name]=(i,adm,xc*KV[i]**2/BASE)
        rhs=np.broadcast_to(np.eye(len(BUSES))[:,4:],(n,len(BUSES),4))
        volt=np.linalg.solve(y,rhs)
        error=np.max(np.abs(y@volt-rhs))
        return volt, branches, float(error)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo",type=Path,default=HERE.parents[2]/"TR4_T4_my-project")
    parser.add_argument("--out",type=Path,default=HERE)
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    m=Model(args.repo)
    base=dict(hour=443,mode="T4-M19",grid="min",damping=0.25,c10_nf=2389.09,
              converter="open",reactor=0.0,cap_ids=tuple(sorted(m.bank_state[443])))
    configs=[]
    def add(name,**kw):
        configs.append(dict(base,**{"case":name,**kw}))
    add("M19_h443_actual_switches")
    add("M19_h0000_actual_switches",hour=0,cap_ids=())
    for mode in ("T4-M19","T4-M20"):
        for strength in ("min","max"):
            for state,ids in [("off",()),("10I",("CAP_LOAD_I",)),("35I",("CAP_NEW_I",)),("all",base["cap_ids"])]:
                for rate in ((0.,) if not ids else (0.,0.06,0.12)):
                    if mode=="T4-M19" and strength=="min" and state=="all" and rate==0:
                        continue
                    add(f"{mode}_{strength}_{state}_r{int(rate*100):02}",mode=mode,grid=strength,cap_ids=ids,reactor=rate)
    for rate in (0.,0.06,0.12):
        for damping in (0.,1.):
            add(f"damping{damping}_r{rate}",damping=damping,reactor=rate)
        for c10 in (500,8000):
            add(f"c10_{c10}_r{rate}",c10_nf=c10,reactor=rate)
        add(f"passiveLCL_r{rate}",converter="passive_LCL",reactor=rate)
    h=np.linspace(1.,50.,1961)
    peaks,orders,curves,defs,stresses=[],[],[],[],[]
    max_error=0
    for c in configs:
        label=c["case"]
        defs.append({**c,"cap_ids":";".join(c["cap_ids"])})
        v,bank,err=m.solve(c,h)
        max_error=max(err,max_error)
        for k,s in enumerate(SITES):
            i=k+4
            z=abs(v[:,i,k])*KV[i]**2/BASE
            candidates=find_peaks(z)[0]
            for rank,j in enumerate(sorted(candidates,key=lambda j:-z[j])):
                peaks.append(dict(case=label,site=s,peak_rank=rank+1,h=h[j],hz=50*h[j],z_ohm=z[j],
                                  peak_to_fundamental=z[j]/z[0]))
            if len(candidates)==0:
                peaks.append(dict(case=label,site=s,peak_rank=0,h="",hz="",z_ohm="",peak_to_fundamental=""))
            for order in SPECTRAL:
                j=int((order-1)*40)
                orders.append(dict(case=label,site=s,h=order,z_ohm=z[j],zfund_ohm=z[0],z_over_zfund=z[j]/z[0]))
                for name,(bi,adm,xc_ohm) in bank.items():
                    amps=abs(adm[j]*v[j,bi,k])*KV[i]/KV[bi]
                    stresses.append(dict(case=label,injection_site=s,h=order,bank=name,
                        bank_phase_ampere_per_injected_ampere=amps,capacitor_phase_volt_per_injected_ampere=amps*xc_ohm/order))
            for j,order in enumerate(h):
                curves.append(dict(case=label,site=s,h=round(float(order),3),z_ohm=round(float(z[j]),9)))
    assert max_error<1e-8
    # An independent exact parallel lossless RLC result checks the resonance search.
    zg=1j*h*(100/711.2); yb=1j*h*(5/100)
    reference=abs(1/(1/zg+yb))
    hand=np.sqrt(711.2/5); scanned=h[np.argmax(reference)]
    assert abs(scanned-hand)<=0.025
    refine_case=configs[0]
    hd=np.linspace(1.,50.,3921)
    dense,_,_=m.solve(refine_case,hd)
    refinement=[]
    for k,s in enumerate(SITES):
        z=abs(dense[:,4+k,k])*KV[4+k]**2/BASE
        j=max(find_peaks(z)[0],key=lambda j:z[j])
        coarse=next(p for p in peaks if p["case"]==refine_case["case"] and p["site"]==s and p["peak_rank"]==1)
        refinement.append(dict(site=s,coarse_h=coarse["h"],refined_h=hd[j],coarse_z_ohm=coarse["z_ohm"],refined_z_ohm=z[j]))
        assert abs(coarse["h"]-hd[j])<=0.02501
    save(args.out/"configurations.csv",defs)
    save(args.out/"peaks.csv",peaks)
    save(args.out/"orders.csv",orders)
    save(args.out/"bank_unit_response.csv",stresses)
    save(args.out/"curves.csv.gz",curves)
    save(args.out/"refinement.csv",refinement)
    qa=dict(n_cases=len(configs),n_sites=4,n_frequencies=len(h),n_impedances=len(curves),max_kcl_residual_pu=max_error,
            handcheck_h=hand,handcheck_sample_h=scanned,actual_mask_hour0=m.bank_state[0],actual_mask_hour443=m.bank_state[443],
            inputs_sha256=m.hashes)
    (args.out/"verification.json").write_text(json.dumps(qa,indent=2),encoding="utf-8")
    print(json.dumps({k:v for k,v in qa.items() if k!="inputs_sha256"}))


if __name__=="__main__":
    main()
