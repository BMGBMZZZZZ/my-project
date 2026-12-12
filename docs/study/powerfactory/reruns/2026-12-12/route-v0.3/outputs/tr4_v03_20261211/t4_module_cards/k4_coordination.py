"""M21 simultaneous CT readback at the feeder pickup, varying actual fault resistance.

3PH uses equal phase resistances to a floating fault point. LL uses one resistor
between the faulted phases. No fault-current or upstream current scaling is applied.
"""
import json
from pathlib import Path
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import k4_island as iso
from k4_island import k, np
from scipy.optimize import brentq

TOL_A=.02
MAX_R_OHM=1e5


def impedance_solution(net,bus,fault,rf,limit):
    n=len(net.names)
    index=net.names.index(bus)
    constraints=np.asarray(k.FAULTS[fault])
    y=np.zeros((2*n+1,2*n+1),complex)
    y[:n,:n],y[n:2*n,n:2*n]=net.y1,net.y2
    y[-1,-1]=net.zero_admittance(index,iso.C10_NF,"isolated")
    phase_map=np.zeros((len(constraints),len(y)),complex)
    phase_map[:,[index,n+index,2*n]]=constraints@k.T
    scale=rf*k.BASE/100
    fault_z=scale*(constraints@constraints.T if fault=="3PH" else np.eye(len(constraints)))
    equations=np.block([[y,phase_map.conjugate().T/3.],[phase_map,-fault_z]])
    source_idx=[k.BESS,k.BESS+n,k.PV]
    basis=np.linalg.solve(equations,np.eye(len(equations),dtype=complex)[:,source_idx])
    coeff=basis[source_idx,:]
    x_virtual=.1
    e=net.voltage[k.BESS]+1j*x_virtual/net.bess_sn*net.ib_pre
    y_virtual=np.asarray([1.,.5],complex)*net.bess_sn/(1j*x_virtual)
    max_b=limit*net.bess_sn
    max_pv=1.2*net.pv_sn
    v0=net.voltage[k.PV]
    prefault_p=net.pv_p
    pv_frame=v0/abs(v0)

    def pv(v):
        if not prefault_p:return 0j
        iq=min(max_pv,max(0.,2*(abs(v0)-abs(v))*net.pv_sn))
        ip=min(np.sqrt(max(0.,max_pv**2-iq**2)),prefault_p/max(abs(v),.01))
        return pv_frame*complex(ip,-iq)

    def evaluate(x,record=False):
        gain=x[0]
        ipv=complex(x[1],x[2])
        factors=gain*y_virtual
        bess=np.linalg.solve(np.eye(2)+factors[:,None]*coeff[:2,:2],
                            factors*(np.asarray([e,0])-coeff[:2,2]*ipv))
        state=basis@np.r_[bess,ipv]
        max_b_current=max(abs(k.T[:,:2]@bess))
        pv_error=ipv-pv(state[k.PV])
        residual=np.asarray([min(1-gain,(max_b-max_b_current)/max_b),pv_error.real,pv_error.imag])
        if not record:return residual
        rhs=np.zeros(len(equations),complex)
        rhs[source_idx]=[*bess,ipv]
        return state,float(max(abs(residual))),float(max(abs(equations@state-rhs))),float(max_b_current/net.bess_sn)

    for guess in ([.45,prefault_p,0.],[1.,0.,0.],[.2,prefault_p,-.4],[.85,prefault_p,-.1]):
        sol=k.root(evaluate,guess,tol=1e-10)
        if 0 < sol.x[0] <= 1+1e-7 and max(abs(evaluate(sol.x)))<1e-8:
            break
    else:
        sol=k.least_squares(evaluate,[.45,prefault_p,0.],bounds=([1e-8,-3,-3],[1.0000001,3,3]),
                            gtol=1e-13,ftol=1e-13,xtol=1e-13)
    state,control,closure,limit_actual=evaluate(sol.x,True)
    if max(control,closure)>1e-7 or not (0 < sol.x[0] <= 1+1e-7) or limit_actual>limit+1e-6:
        raise ValueError(f"Equivalent K4 solution infeasible at R={rf:g} Ω: {control:g}, {closure:g}, {limit_actual:g}")
    return iso.volts(net,state,bus),control,closure,limit_actual


def records(data,rows,control_rows,voltage_rows,pickup,metal):
    sample=next(r for r in data["line"] if r["line_id"]=="LINE_STATION_I")
    impedance,shunt=iso.cable(sample,10,1.)
    outputs=[]
    for section in rows:
        sid=section["section_id"]
        ctl={r["element_id"]:float(r["value"]) for r in control_rows if r["section_id"]==sid}
        pf_vm={r["bus_id"]:float(r["vm_pu"]) for r in voltage_rows if r["section_id"]==sid}
        for count in ([4,1] if sid=="S006" else [4]):
            keep=tuple("BESS_"+x for x in "BCD")
            source=data if count==4 else {**data,
                "line":[r for r in data["line"] if r["line_id"] not in ["LINE_"+x for x in keep]],
                "transformer":[r for r in data["transformer"] if r["tr_id"] not in ["TR_"+x for x in keep]],
                "static_generator":[r for r in data["static_generator"] if r["sgen_id"] not in keep]}
            base=k.Circuit(source,section,pf_vm,ctl)
            net,_=iso.feeder_network(base,source,section,sample)
            for feeder,amps in pickup.items():
                line=iso.FEEDERS[feeder]
                feeder_category=feeder.removeprefix("LOAD_I_")
                for limit in (1.5,1.1):
                    for fault in ("3PH","LL"):
                        key=(sid,str(count),feeder_category,str(limit),fault)
                        reference=metal[key]
                        result=dict(mode="M21",section=sid,bess_count=count,pcs_limit=limit,neg="admittance_0.5",
                                    feeder=feeder,location=line,fault=fault,downstream_pickup_a=amps,upstream="TR_MAIN_I_LV",
                                    scope=("primary_4pcs_1p5" if limit==1.5 else "conservative_4pcs_1p1") if count==4
                                          else "conditional_single_s_circle",
                                    source=reference["source"],source_line=reference["source_line"])
                        iso.base_info(result,net,net.voltage)
                        sol_cache={}
                        def read_at(rf):
                            if rf not in sol_cache:
                                voltage,control,closure,cap=impedance_solution(net,line,fault,rf,limit)
                                fresh=dict(rf_ohm=rf,control_residual_pu=control,kcl_residual_pu=closure,pcs_max_phase_pu=cap)
                                iso.line_quantity(fresh,"feeder_i",voltage[line],voltage["LOAD10_I"],impedance,shunt,10.)
                                iso.transformer_low_side(fresh,"TR_MAIN_I",voltage,ctl,source)
                                iso.voltage_quantity(fresh,"local",voltage["LOAD10_I"])
                                sol_cache[rf]=fresh
                            return sol_cache[rf]
                        try:
                            initial=read_at(0.)
                            assert abs(initial["feeder_i_max_ka"]-float(reference["feeder_i_max_ka"]))<1e-7
                            assert abs(initial["tr_main_i_lv_i_max_ka"]-float(reference["tr_main_i_lv_i_max_ka"]))<1e-7
                            def pickup_error(rf):
                                return 1000*read_at(rf)["feeder_i_max_ka"]-amps
                            if pickup_error(0.) < 0:
                                raise ValueError("Metallic terminal fault already below pickup")
                            grid=[0.,*np.geomspace(.01,MAX_R_OHM,30)]
                            errors=[pickup_error(r) for r in grid]
                            brackets=[(l,r) for l,r,f1,f2 in zip(grid,grid[1:],errors,errors[1:]) if f1>=0>f2]
                            if len(brackets)!=1:
                                raise ValueError(f"Expected one detected falling pickup crossing; {len(brackets)}")
                            low,high=brackets[0]
                            match=brentq(pickup_error,low,high,xtol=1e-8)
                            error=pickup_error(match)
                            if abs(error)>TOL_A:
                                raise ValueError(f"Residual at calculated pickup = {error:g} A")
                            raw=read_at(match)
                            up=raw["tr_main_i_lv_i_max_ka"]*1000
                            short=initial["tr_main_i_lv_i_max_ka"]*1000
                            selected_phase=max("abc",key=lambda p:raw["feeder_i_"+p+"_ka"])
                            upper_same_phase=raw["tr_main_i_lv_i_"+selected_phase+"_ka"]*1000
                            selected_fault_phases=np.any(np.asarray(k.FAULTS[fault])!=0,axis=0)
                            short_phase_min=min(initial["tr_main_i_lv_i_"+p+"_ka"]*1000 for p,use in zip("abc",selected_fault_phases) if use)
                            result.update(status="converged",valid=1,error="",boundary_rf_ohm=match,rf_bracket_low_ohm=low,
                                          rf_bracket_high_ohm=high,pickup_residual_a=error,downstream_boundary_a=amps+error,
                                          downstream_controlling_phase=selected_phase,upstream_same_phase_a=upper_same_phase,
                                          upstream_boundary_max_a=up,coordination_lower_1p1_a=1.1*up,
                                          upstream_metallic_max_a=short,upstream_metallic_min_faulted_phase_a=short_phase_min,
                                          near_backup_upper_1p3_a=short_phase_min/1.3,
                                          remote_backup_upper_1p2_a=short_phase_min/1.2,
                                          point_window=int(1.1*up<=short_phase_min/1.3),
                                          number_of_fault_solves=len(sol_cache),**raw)
                        except (ValueError,AssertionError,np.linalg.LinAlgError) as exc:
                            result.update(status="unverified",valid=0,error=str(exc) or "K4 R=0 regression failed",
                                          number_of_fault_solves=len(sol_cache))
                        outputs.append(result)
            print(sid,count,[(fault,sum(r["valid"] for r in outputs if r["section"]==sid and r["bess_count"]==count and r["fault"]==fault))
                            for fault in ("3PH","LL")],flush=True)
    return outputs


def main():
    data={name:k.rows(iso.HAND/"build"/f"{name}.csv") for name in ("load","motor","line","transformer","static_generator","earthing_transformer","shunt")}
    sections=[r for r in k.rows(iso.HAND/"sections.csv") if r["state"]=="I" and not any(float(r[g+"_p_mw"]) for g in ("GEN_A","GEN_B"))]
    ctrl=[r for r in k.rows(iso.EXPORTS/"pkg2_controls.csv") if r["mode_id"]=="T4-M21" and r["event_id"]=="NONE" and r["value"]!="NA"]
    v=[r for r in k.rows(iso.EXPORTS/"pkg2_bus.csv") if r["mode_id"]=="T4-M21" and r["event_id"]=="NONE" and r["vm_pu"]!="NA"]
    metal={(r["section"],r["bess_count"],r["feeder"],r["pcs_limit_pu"],r["fault"]):
           dict(r,source="k4_island_feeders.csv",source_line=i)
           for i,r in enumerate(k.rows(HERE/"k4_island_feeders.csv"),2) if r["neg_strategy"]=="admittance_0.5"}
    pick={n:r["study_pickup_a"] for n,r in json.loads((HERE/"t2_settings.json").read_text(encoding="utf-8"))["feeders"].items()}
    result=records(data,sections,ctrl,v,pick,metal)
    assert len(result)==72
    iso.write_csv(HERE/"k4_coordination_boundary.csv",iso.same_fields(result))
    for scope in sorted({r["scope"] for r in result}):
        points=[r for r in result if r["scope"]==scope]
        valid=[r for r in points if r["valid"]]
        print(scope,len(valid),"/",len(points))
        if not valid:continue
        lower=max(r["coordination_lower_1p1_a"] for r in valid)
        upper=min(r["near_backup_upper_1p3_a"] for r in valid)
        print("combined headroom to verify",lower,upper)


if __name__=="__main__":
    main()
