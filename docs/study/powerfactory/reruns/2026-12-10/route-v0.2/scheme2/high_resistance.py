"""Drawing-2 I01 single-phase faults: CT measurements on two physical feeder heads."""
import json
from contextlib import nullcontext
from unittest.mock import patch

import networkx as nx
from rerun import HERE, WF, M, SC, drawing_model, read, save
from grounding_review import get_params, modified_sequence

RF=(0,10,100,300,1000,2000,3000,10000)


def main():
    cfg,m=drawing_model()
    mode=M.normal_mode(m,"island")
    plans=json.loads((WF/"S2-base/case.json").read_text(encoding="utf-8"))["remedy"]["plans"]
    ref={(r["plan"],r["relay"]):r for r in read(HERE/"remedy_windows.csv") if r["formula"]=="F-5"}
    relays=["FX1","LF1"]
    measurements=[]
    max_voltage_error=0.0
    g=nx.Graph()
    g.add_edges_from((a,b) for a,b,_ in m.closed_edges(mode))
    downstream={}
    for relay in relays:
        b=m.branch(relay)
        t=g.copy()
        t.remove_edge(b["f"],b["t"])
        downstream[relay]=nx.node_connected_component(t,b["t"])
    original_y=SC.fault_y012
    for plan in ("original","A","B"):
        params={} if plan=="original" else get_params(plan,plans[plan]["measures"])
        seqnet=SC.SeqNet if not params else modified_sequence(plan,params)
        for smp in SC.theta_samples(cfg):
            net=seqnet(m,mode,smp,False)
            for bus in net.buses:
                j=net.ix[bus]
                zb=net.kv[j]**2/SC.SB
                for ohms in RF:
                    adapter=(patch.object(SC,"fault_y012",lambda name:original_y(name,zb/ohms))
                             if ohms else nullcontext())
                    with adapter:
                        sol=net.solve(bus,"1ph")
                    if not sol["ok"]:
                        raise ValueError(f"Unsolved {plan}/{bus}/{ohms}/{smp['name']}")
                    v=sol["V012"]
                    if ohms:
                        ua=(SC.A@v[:,j])[0]
                        phase_volts=abs(ua)*net.kv[j]*1000/(3**0.5)
                        err=abs(phase_volts-ohms*sol["ik_ka"]*1000)
                        max_voltage_error=max(err,max_voltage_error)
                    for relay in relays:
                        current,node=net.branch_current(v,relay,"f")
                        meas=3*abs(current[0])*net.ibase[node]*1000
                        pos=("forward_end" if bus==m.branch(relay)["t"] else
                             "forward_beyond" if bus in downstream[relay] else "reverse_external")
                        measurements.append(dict(plan=plan,relay=relay,sample=smp["name"],fault_bus=bus,rf_ohm=ohms,
                                                 location=pos,feeder_ct_3i0_a=meas,fault_earth_a=sol["ik_ka"]*1000))
    windows=[]
    for plan in ("original","A","B"):
        for relay in relays:
            matches=[r for r in measurements if (r["plan"],r["relay"])==(plan,relay)]
            reverse=[r for r in matches if r["location"]=="reverse_external"]
            metal=max((r for r in reverse if r["rf_ohm"]==0),key=lambda r:r["feeder_ct_3i0_a"])
            worst=max(reverse,key=lambda r:r["feeder_ct_3i0_a"])
            for rf in RF:
                select=[r for r in matches if r["rf_ohm"]==rf]
                outside=max((r for r in select if r["location"]=="reverse_external"),key=lambda r:r["feeder_ct_3i0_a"])
                end=min((r for r in select if r["location"]=="forward_end"),key=lambda r:r["feeder_ct_3i0_a"])
                lo=metal["feeder_ct_3i0_a"]*cfg["protection"]["k_rel_0"]
                hi=end["feeder_ct_3i0_a"]/cfg["protection"]["k_sen_0"]
                windows.append(dict(plan=plan,relay=relay,rf_ohm=rf,external_metal_max_ct_a=metal["feeder_ct_3i0_a"],
                                    external_metal_bus=metal["fault_bus"],external_metal_sample=metal["sample"],
                                    external_same_rf_max_ct_a=outside["feeder_ct_3i0_a"],
                                    all_rf_external_max_ct_a=worst["feeder_ct_3i0_a"],all_rf_external_max_rf=worst["rf_ohm"],
                                    end_min_ct_a=end["feeder_ct_3i0_a"],end_bus=end["fault_bus"],end_sample=end["sample"],
                                    end_fault_earth_a_same_sample=end["fault_earth_a"],lo_a=lo,hi_a=hi,
                                    feasible_metallo=lo<=hi,feasible_all_rf=worst["feeder_ct_3i0_a"]*cfg["protection"]["k_rel_0"]<=hi))
                if rf==0:
                    earlier=ref[plan,relay]
                    assert abs(lo-float(earlier["lo"]))<1e-4 and abs(hi-float(earlier["hi"]))<1e-4,(plan,relay,lo,hi,earlier)
    assert max_voltage_error<1e-7, max_voltage_error
    assert len(measurements)==3*15*16*len(RF)*2
    save(HERE/"high_resistance_ct.csv",measurements)
    save(HERE/"high_resistance_windows.csv",windows)
    qa=dict(plans=3,buses=16,samples=15,rf_ohm=RF,solved=len(measurements)//2,ct_measurements=len(measurements),
            regression_window_endpoints=12,rf_times_if_equals_ua_max_error_volts=max_voltage_error,
            downstream={k:sorted(v) for k,v in downstream.items()})
    (HERE/"high_resistance_checks.json").write_text(json.dumps(qa,indent=2),encoding="utf-8")
    print(qa)


if __name__=="__main__":
    main()