"""Re-solve the largest-difference cell with frozen PF dispatch and a locked-rotor load."""
import csv
import io
import json
import math
from pathlib import Path
import sys
import pandapower as pp
from perunit_study.pf.selfcheck import readback_net


def table(entries):
    buf=io.StringIO()
    w=csv.DictWriter(buf,fieldnames=list(entries[0]))
    w.writeheader()
    w.writerows(entries)
    return buf.getvalue()


def rows(path):
    with path.open(newline="",encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def run(results, hand):
    actual=json.loads((results/"pkg7_run.json").read_text(encoding="utf8"))
    cell=next(c for c in actual["cases"] if c["state"]=="S001-MS-MOTOR_I" and c["mode"]=="T4-M21")
    op=cell["frozen_prestart"]
    key="S001-MS-MOTOR_I@T4-M21"
    suffix="_p_mw"
    mode=next(m for m in rows(hand/"modes.csv") if m["mode_id"]==cell["mode"])
    state=next(m for m in rows(hand/"motor_start_states.csv") if m["state_id"]==cell["state"])
    def withcell(rs):
        return [dict(r,cell_id=key) for r in rs]
    texts={"build/"+f.name:f.read_text(encoding="utf8") for f in (hand/"build").glob("*.csv")}
    motors=rows(hand/"build/motor.csv")
    start=next(m for m in motors if m["motor_id"]==state["motor"])
    # The two disconnected PCC buses do not supply the network in this mode.
    st={k:v for k,v in mode.items() if k.startswith("SW_")}
    for x,v in op["taps"].items(): st[x+"_tap"]=v
    texts["reference/state.csv"]=table(withcell([st]))
    texts["reference/branch.csv"]=table(withcell([dict(branch_id=k,in_service=1) for k in op["branch"]]))
    texts["reference/bus.csv"]=table(withcell([dict(bus_id=k,vm_pu=v,va_degree=0.) for k,v in op["bus"].items()]))
    texts["reference/source.csv"]=table(withcell([dict(source_id=k,pf_role="slack" if k=="BESS_A" else "pq",p_mw=v[0],q_mvar=v[1])
                                                 for k,v in op["source"].items()]))
    loads=[]
    for x in rows(hand/"build/load.csv"):
        k=x["load_id"]
        p=-float(state[k+suffix])
        loads.append(dict(load_id=k,in_service=1,p_mw=p,q_mvar=p*float(x["q_rated_mvar"])/float(x["p_rated_mw"])))
    for m in motors:
        k=m["motor_id"]
        p=-float(state[k+suffix])
        loads.append(dict(load_id=k,in_service=int(k!=start["motor_id"]),p_mw=p,q_mvar=p*math.tan(math.acos(float(m["cos_phi"])))))
    texts["reference/load.csv"]=table(withcell(loads))
    texts["reference/shunt.csv"]=table(withcell([dict(cap_id=k,in_service=0,q_inj_mvar=0) for k in op["shunts"]]))
    net,idx=readback_net(texts,key)
    for x in rows(hand/"build/shunt.csv"):
        k=x["cap_id"]
        if op["shunts"][k]:
            pp.create_shunt(net,idx[x["bus"]],q_mvar=-float(x["q_rated_mvar"])*op["shunts"][k])
    target=idx[start["bus"]]
    pp.runpp(net,calculate_voltage_angles=True,tolerance_mva=1e-10)
    before=float(net.res_bus.vm_pu.at[target])
    s=float(start["s_rated_mva"])*float(start["lrc_pu"])
    cos=float(start["start_cos_phi"])
    pp.create_shunt(net,target,p_mw=s*cos,q_mvar=s*math.sqrt(1-cos*cos))
    pp.runpp(net,calculate_voltage_angles=True,tolerance_mva=1e-10)
    during=float(net.res_bus.vm_pu.at[target])
    report=dict(cell=key,comparison="Positive-sequence load flow with a stiff voltage reference at BESS_A and fixed 100% impedance at the motor; same PF pre-start source settings, taps and capacitors. Diagnostic only.",
                solver="pandapower "+pp.__version__,before_pu=before,during_pu=during,
                native_pf_bus_pre=op["bus"][start["bus"]],native_pf_during=cell["during_bus"]["value"],locked_rotor_mva=s,
                pf_taps={k:v for k,v in op["taps"].items() if k.startswith("TR_MAIN")},pf_shunts=op["shunts"])
    (results/"matched_impedance_diagnostic.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(json.dumps(report,ensure_ascii=True))


if __name__=="__main__":
    run(Path(sys.argv[1]),Path(sys.argv[2]))
