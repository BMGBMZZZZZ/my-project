"""Read-only K4 reprocessing with 10 kV feeder proxies and an N=1 PCS sensitivity.

The archived solver and case files are immutable inputs. At 1.5 In the current
limit remains in force until protection clears the fault. The 1.1 In case is a
separate study point rather than a later time stage.
"""
from copy import copy
import csv
import hashlib
import json
from math import sqrt as math_sqrt
import sys
from pathlib import Path
from types import MethodType

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
ROUTE = ROOT / "outputs/tr4_archive/TR4-PF-v0.11-2026-12-11/docs/study/powerfactory/reruns/2026-12-10/route-v0.2"
RESULTS = ROOT / "TR4_T4_my-project/docs/study/results"
HAND = RESULTS / "pf_handover/T4"
EXPORTS = RESULTS / "pf_exports/T4"
sys.path.insert(0, str(ROUTE / "k4"))
import run_k4 as k
import numpy as np

C10_NF = 13 / (k.ROOT3 * 10000 * 2 * np.pi * 50) * 1e9
FEEDERS = {f"LOAD_I_{tag}": f"F_I_{tag}" for tag in ("IMPORTANT", "GENERAL")}
STATION_POINTS = (("NEW35", None), ("LOAD35", None), ("LOAD10_I", None), ("LOAD10_II", None),
                  ("LINE_I_05", .05), ("LINE_I_50", .50), ("LINE_I_95", .95))


def write_csv(path, records):
    with path.open("w", encoding="utf-8-sig", newline="") as fp:
        out = csv.DictWriter(fp, fieldnames=list(records[0]))
        out.writeheader()
        out.writerows(records)


def expand(net, extra):
    net = copy(net)
    net.names = k.BUSES + list(extra)
    net.y1, net.y2, net.y0 = (np.pad(y, ((0, len(extra)), (0, len(extra)))) for y in (net.y1, net.y2, net.y0))
    return net


def add_pi(net, start, end, z, half_shunt):
    for y, impedance, shunt in zip((net.y1, net.y2, net.y0), z, half_shunt):
        k.stamp(y, start, end, impedance)
        y[start,start] += shunt
        y[end,end] += shunt


def cable(row, kv, km):
    zbase = kv**2/k.BASE
    z1 = complex(float(row["r_ohm_per_km"]), float(row["x_ohm_per_km"]))*km/zbase
    z0 = complex(float(row["r0_ohm_per_km"]), float(row["x0_ohm_per_km"]))*km/zbase
    b1 = 1j*np.pi*50*float(row["c_nf_per_km"])*1e-9*km*zbase
    b0 = 1j*np.pi*50*float(row["c0_nf_per_km"])*1e-9*km*zbase
    return np.asarray([z1,z1,z0]),np.asarray([b1,b1,b0])


def unstamp_load(net, original):
    for i in range(len(original.load)):
        shunt = original.load[i].conjugate()/abs(original.voltage[i])**2
        net.y1[i,i] -= shunt
        net.y2[i,i] -= shunt
    net.load = np.pad(original.load, (0, len(net.names)-len(original.load)))


def restore_load(net, vref):
    size = len(net.names)
    desired = -net.load.copy()
    desired[k.PV] += net.pv_p
    guess = np.r_[net.voltage,np.repeat(net.voltage[k.idx("BUS_LOAD_10_I")],size-len(net.voltage))]
    def voltage(x):
        return np.r_[vref, x[:size-1]+1j*x[size-1:]]
    def mismatch(x):
        u=voltage(x)
        delta=(u*(net.y1@u).conjugate()-desired)[1:]
        return np.r_[delta.real,delta.imag]
    sol=k.root(mismatch,np.r_[guess[1:].real,guess[1:].imag],tol=1e-11)
    if max(abs(mismatch(sol.x)))>1e-8:
        raise ValueError(f"Unresolved prefault state for {net.sec}: {sol.message}")
    net.voltage = voltage(sol.x)
    net.ib_pre = (net.y1@net.voltage)[k.BESS]
    for i, power in enumerate(net.load):
        shunt = power.conjugate()/abs(net.voltage[i])**2
        net.y1[i,i] += shunt
        net.y2[i,i] += shunt


def set_zero_domains(net, domains):
    net.zero_domains = domains
    def zero_at(self, f, c10_nf, ground10):
        assert ground10 == "isolated"
        domain = next(nodes for nodes in self.zero_domains if f in nodes)
        column = np.linalg.inv(self.y0[np.ix_(domain,domain)])[:,domain.index(f)]
        return 1/column[domain.index(f)]
    net.zero_admittance = MethodType(zero_at,net)
    return net


def feeder_network(base, data, section, sample_cable):
    net=expand(base, FEEDERS.values())
    unstamp_load(net,base)
    c_residual = C10_NF - 2*float(sample_cable["c0_nf_per_km"])
    assert c_residual > 0
    for side in ("I","II"):
        bus=net.names.index("LOAD10_"+side)
        net.y0[bus,bus] += 2j*np.pi*50*(c_residual if side=="I" else C10_NF)*1e-9*10**2/k.BASE
    for physical in data["load"]:
        feeder_id=physical["load_id"]
        if feeder_id not in FEEDERS:
            continue
        start=k.idx(physical["bus"])
        end=net.names.index(FEEDERS[feeder_id])
        p=float(section[feeder_id+"_p_mw"])/k.BASE
        pq=p*(1+1j*float(physical["q_rated_mvar"])/float(physical["p_rated_mw"]))
        net.load[start]-=pq
        net.load[end]+=pq
        add_pi(net,start,end,*cable(sample_cable,10,1.0))
    restore_load(net,base.voltage[k.BESS])
    domains=[[1,3,4,5],[6,8,9],[7]]
    healthy_delta = max(abs(abs(net.voltage[:8])-abs(base.voltage)))
    assert healthy_delta<.003, healthy_delta
    return set_zero_domains(net,domains),healthy_delta


def station_network(base, segment, sample_cable):
    net=expand(base,["LINE_I_INTERNAL"] if segment else [])
    if segment is not None:
        z, b = cable(sample_cable,35,1.0)
        for y,zi,bi in zip((net.y1,net.y2,net.y0),z,b):
            k.stamp(y,4,5,-zi)
            y[4,4] -= bi
            y[5,5] -= bi
        add_pi(net,4,8,z*segment,b*segment)
        add_pi(net,8,5,z*(1-segment),b*(1-segment))
    for bus in [6,7]:
        net.y0[bus,bus] += 2j*np.pi*50*C10_NF*1e-9*10**2/k.BASE
    # Retain the original anchored K4 prefault conditions, as PR #20 does.
    if segment is not None:
        net.voltage=np.r_[base.voltage,(1-segment)*base.voltage[4]+segment*base.voltage[5]]
    return set_zero_domains(net,[[1,3,4,5]+([8] if segment else []),[6],[7]])


def fault_case(net, bus):
    """K4 assigns the 10 kV base at its network indexes 6 and 7."""
    original=net.names.index(bus)
    if original < len(k.BUSES) or bus == "LINE_I_INTERNAL":
        return net
    props=copy(net)
    order=np.arange(len(net.names))
    order[6],order[original]=original,6
    props.names=[net.names[i] for i in order]
    props.y1,props.y2,props.y0=(y[np.ix_(order,order)] for y in (net.y1,net.y2,net.y0))
    props.load,props.voltage=net.load[order],net.voltage[order]
    inv={i:j for j,i in enumerate(order)}
    return set_zero_domains(props,[[inv[i] for i in ns] for ns in net.zero_domains])


def volts(net, ans, fault):
    n=len(net.names)
    f=net.names.index(fault)
    u0=np.zeros(n,complex)
    connected=next(ns for ns in net.zero_domains if f in ns)
    col=np.linalg.inv(net.y0[np.ix_(connected,connected)])[:,connected.index(f)]
    u0[connected]=ans[2*n]*col/col[connected.index(f)]
    return {name: seq for name,seq in zip(net.names,np.stack([ans[:n],ans[n:2*n],u0],axis=1))}


def phase_quantity(result, prefix, phases, unit):
    for key, val in zip("abc",phases):
        result[prefix+"_"+key+"_"+unit]=float(abs(val))
        result[prefix+"_"+key+"_angle_deg"]=float(np.angle(val,deg=True))
    result[prefix+"_max_"+unit]=float(max(abs(phases)))


def voltage_quantity(result,prefix,seq):
    phase_quantity(result,prefix,k.T@seq,"pu")
    result.update({prefix+"_u1_pu":float(abs(seq[0])),prefix+"_u2_pu":float(abs(seq[1])),
                   prefix+"_3u0_pu":float(3*abs(seq[2])),prefix+"_u0_pu":float(abs(seq[2])),
                   prefix+"_u_min_ll_pu":float(min(abs(k.T@seq-np.roll(k.T@seq,1)))/k.ROOT3)})


def line_quantity(result,prefix,v_to_at_ct,v_from_at_ct,z,b,kv):
    seq = (v_from_at_ct-v_to_at_ct)/z+v_from_at_ct*b
    phase=k.T@seq*k.BASE/(k.ROOT3*kv)
    phase_quantity(result,prefix,phase,"ka")
    result[prefix+"_3i0_ka"]=float(abs(sum(phase)))
    return phase


def transformer_low_side(result,tag,volt,ctl,data):
    unit=next(row for row in data["transformer"] if row["tr_id"]==tag)
    left=volt["LOAD35"]
    right=volt["LOAD10_"+tag.removeprefix("TR_MAIN_")]
    sn=float(unit["sn_mva"])
    rx=float(unit["ukr_percent"])/sn
    zz=float(unit["uk_percent"])/sn
    z=complex(rx,np.sqrt(zz**2-rx**2))*k.BASE/100
    shift=np.deg2rad(float(unit["phase_shift_degree"]))
    a=(1+ctl[tag]*float(unit["tap_step_percent"])/100)*np.exp(1j*shift)
    current=k.T@np.array([(left[0]/a-right[0])/z,(left[1]/a.conjugate()-right[1])/z,0])*k.BASE/(k.ROOT3*10)
    phase_quantity(result,tag.lower()+"_lv_i",current,"ka")


def base_info(rec, top, voltage):
    power = voltage[k.BESS]*top.ib_pre.conjugate()*k.BASE
    p,q=power.real,power.imag
    max_p=top.bess_sn*k.BASE
    max_q_s_circle=math_sqrt(max(0.,max_p**2-p**2))
    max_q_fixed=.2*max_p
    vm=abs(voltage)
    rec.update(prefault_bess_mw=float(p),prefault_bess_mvar=float(q),prefault_bess_mva=float(abs(power)),
               prefault_bus_min_pu=float(min(vm)),prefault_bus_max_pu=float(max(vm)),
               prefault_pq_inside_nameplate=int(abs(p)<=max_p+1e-8 and abs(q)<=max_q_s_circle+1e-8 and abs(power)<=max_p+1e-8),
               prefault_q_available_s_circle_mvar=float(max_q_s_circle),
               prefault_q_fixed_limit_mvar=float(max_q_fixed),
               prefault_q_inside_fixed_limit=int(abs(q)<=max_q_fixed+1e-8),
               tie10_in_service=0,tie10_current_ka=0.)


def calculate(net,bus,limit,policy,record):
    trial=fault_case(net,bus)
    snap=[]
    try:
        short=k.solve_fault(trial,bus,record["fault"],"single_stage",policy,.10,limit,1.2,C10_NF,observe=snap.append)
    except (ValueError,np.linalg.LinAlgError) as exc:
        record.update(valid=0,error=str(exc),neg_strategy="admittance_0.5" if policy else "suppress")
        return None
    record.update({key:short[key] for key in (
        "neg_strategy","bess_max_phase_pu","kcl_residual_pu","control_residual_pu","fault_boundary_residual_pu",
        "bess_min_line_voltage_pu","v1_bess_pu","v2_bess_pu","ia_ka","ib_ka","ic_ka","ik_min_faulted_phase_ka",
        "i_earth_ka")})
    record["valid"]=int(max(short[q] for q in ("kcl_residual_pu","control_residual_pu","fault_boundary_residual_pu"))<1e-6
                        and short["bess_max_phase_pu"] <= limit+1e-6)
    record["error"]="" if record["valid"] else "Residual or phase current cap exceeded"
    return volts(trial,snap[0],bus)


def cases(base, data, section, ctl, src_count, cable_data):
    feeder_rows,station_rows=[],[]
    feeder, delta=feeder_network(base,data,section,cable_data)
    feeders=[("IMPORTANT","F_I_IMPORTANT"),("GENERAL","F_I_GENERAL")]
    z,b=cable(cable_data,10,1.0)
    for label,bus in feeders:
        for fault in k.FAULTS:
            for limit in (1.5,1.1):
                for policy in (.5,0):
                    rec=dict(mode="T4-M21",section=section["section_id"],bess_count=src_count,pcs_limit_pu=limit,
                             fault=fault,feeder=label,location=bus,fault_r_ohm=0.,prefault_proxy_shift_pu=float(delta))
                    base_info(rec,feeder,feeder.voltage)
                    v=calculate(feeder,bus,limit,policy,rec)
                    if v is not None:
                        line_quantity(rec,"feeder_i",v[bus],v["LOAD10_I"],z,b,10.)

                        faulted=np.any(np.array(k.FAULTS[fault])!=0,axis=0)
                        rec["feeder_i_min_faulted_ka"]=min(rec["feeder_i_"+ph+"_ka"] for ph,yes in zip("abc",faulted) if yes)
                        voltage_quantity(rec,"local",v["LOAD10_I"])
                        voltage_quantity(rec,"end",v[bus])
                        transformer_low_side(rec,"TR_MAIN_I",v,ctl,data)
                        transformer_low_side(rec,"TR_MAIN_II",v,ctl,data)
                    feeder_rows.append(rec)
    z,b=cable(cable_data,35,1.)
    for label,a in STATION_POINTS:
        net=station_network(base,a,cable_data)
        bus="LINE_I_INTERNAL" if a else label
        for fault in k.FAULTS:
            for limit in (1.5,1.1):
                for policy in (.5,0):
                    rec=dict(mode="T4-M21",section=section["section_id"],bess_count=src_count,pcs_limit_pu=limit,
                             fault=fault,zone="internal" if a else "external",location=label,fraction_from_new=a,fault_r_ohm=0.)
                    base_info(rec,net,net.voltage)
                    v=calculate(net,bus,limit,policy,rec)
                    if v is not None:
                        left=line_quantity(rec,"new_end_i",v[bus] if a else v["LOAD35"],v["NEW35"],z*(a or 1),b*(a or 1),35.)
                        right=line_quantity(rec,"load_end_i",v[bus] if a else v["NEW35"],v["LOAD35"],z*(1-a if a else 1),b*(1-a if a else 1),35.)
                        rec.update(diff_i_max_ka=float(max(abs(left+right))),rest_i_max_ka=float(max((abs(left)+abs(right))/2)),
                                   ct_5pct_external_error_bound_ka=float(max(abs(left+right)+.05*(abs(left)+abs(right)))),
                                   ct_5pct_internal_diff_floor_ka=float(max(np.maximum(0,abs(left+right)-.05*(abs(left)+abs(right))))))
                        for ph,x,y in zip("abc",left,right):
                            rec["diff_i_"+ph+"_ka"]=float(abs(x+y))
                            rec["rest_i_"+ph+"_ka"]=float((abs(x)+abs(y))/2)
                        charge=(v["NEW35"]+v["LOAD35"])*b if not a else (v["NEW35"]*a+v[bus]+v["LOAD35"]*(1-a))*b

                        calc=left+right-(k.T@charge)*k.BASE/(k.ROOT3*35)
                        rec["line_current_closure_ka"]=max(abs(calc)) if not a else None
                        if a:
                            ix=sorted(abs(calc),reverse=True)
                            iy=sorted((rec["ia_ka"],rec["ib_ka"],rec["ic_ka"]),reverse=True)
                            rec["line_current_closure_ka"]=float(max(abs(x-y) for x,y in zip(ix,iy)))
                        voltage_quantity(rec,"new_end",v["NEW35"])
                        voltage_quantity(rec,"load_end",v["LOAD35"])
                        transformer_low_side(rec,"TR_MAIN_I",v,ctl,data)
                        transformer_low_side(rec,"TR_MAIN_II",v,ctl,data)
                    station_rows.append(rec)
    return feeder_rows,station_rows


def same_fields(records):
    cols=dict.fromkeys(key for row in records for key in row)
    return [dict(cols,**row) for row in records]


def main():
    files=[]
    def read(path):
        files.append(path)
        return k.rows(path)
    data={name:read(HAND/"build"/f"{name}.csv") for name in
          ("load","motor","line","transformer","static_generator","earthing_transformer","shunt")}
    mode=next(r for r in read(HAND/"modes.csv") if r["mode_id"]=="T4-M21")
    assert all(mode[j]=="1" for j in ("SW_TIE_NEW_35","SW_TIE_LOAD_35","SW_ZIG_I","SW_LINE_STATION_I","SW_LINE_STATION_II"))
    assert all(mode[j]=="0" for j in ("SW_TIE_LOAD_10","SW_ZIG_II","SW_PCC_MINE_35","SW_PCC_NEW_35"))
    selected=[r for r in read(HAND/"sections.csv") if r["state"]=="I" and all(not float(r[g+"_p_mw"]) for g in ("GEN_A","GEN_B"))]
    assert len(selected)==8
    control_rows=[r for r in read(EXPORTS/"pkg2_controls.csv") if r["mode_id"]=="T4-M21" and r["event_id"]=="NONE" and r["value"]!="NA"]
    vm_rows=[r for r in read(EXPORTS/"pkg2_bus.csv") if r["mode_id"]=="T4-M21" and r["event_id"]=="NONE" and r["vm_pu"]!="NA"]
    src=["BESS_"+i for i in "BCD"]
    sample=next(r for r in data["line"] if r["line_id"]=="LINE_STATION_I")
    cases_feeder,cases_station=[],[]
    for s in selected:
        ctl={r["element_id"]:float(r["value"]) for r in control_rows if r["section_id"]==s["section_id"]}
        pf_vm={r["bus_id"]:float(r["vm_pu"]) for r in vm_rows if r["section_id"]==s["section_id"]}
        for count in ([4,1] if s["section_id"]=="S006" else [4]):
            dat=data if count==4 else {**data,
                 "line":[r for r in data["line"] if r["line_id"] not in ["LINE_"+g for g in src]],
                 "transformer":[r for r in data["transformer"] if r["tr_id"] not in ["TR_"+g for g in src]],
                 "static_generator":[r for r in data["static_generator"] if r["sgen_id"] not in src]}
            circuit=k.Circuit(dat,s,pf_vm,ctl)
            if count==4: assert circuit.vm_error < 2e-6
            a,b=cases(circuit,dat,s,ctl,count,sample)
            cases_feeder.extend(a)
            cases_station.extend(b)
            print(s["section_id"],count,"BESS",a[0]["prefault_bess_mw"],a[0]["prefault_bess_mvar"],flush=True)
    for name,rows in [("k4_island_feeders",cases_feeder),("k4_island_station_line",cases_station)]:
        write_csv(HERE/(name+".csv"),same_fields(rows))
    assert len(cases_feeder)==288 and len(cases_station)==1008
    closures=[r["line_current_closure_ka"] for r in cases_station if r.get("line_current_closure_ka") is not None]
    check=dict(scope="T4-M21 offline K4 with isolated 10 kV topology",n_feeders=len(cases_feeder),
                n_stations=len(cases_station),valid_feeders=sum(r["valid"] for r in cases_feeder),
                valid_stations=sum(r["valid"] for r in cases_station),proxy_length_km=1.0,
                proxy_parameter_source="LINE_STATION_I row of line.csv",
                c10_total_nf_per_phase=C10_NF,c10_local_residual_nf_per_phase=C10_NF-2*float(sample["c0_nf_per_km"]),
                prefault_bess_admission='S circle; old +/-5.04 Mvar per PCS compared separately',
                largest_station_closure_ka=float(max(closures)),inputs_sha256={str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in [*files,ROUTE/"k4/run_k4.py"]})
    assert check["largest_station_closure_ka"]<1e-7,check
    (HERE/"k4_island_checks.json").write_text(json.dumps(check,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(f'{check["valid_feeders"]}/{len(cases_feeder)} feeder points; {check["valid_stations"]}/{len(cases_station)} line points')


if __name__=="__main__":
    main()

