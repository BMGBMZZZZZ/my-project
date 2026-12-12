"""Run the native S7 F2 cases with a terminal phase-current projection."""
from argparse import ArgumentParser
import hashlib
from pathlib import Path
import sys
from types import SimpleNamespace

HERE=Path(__file__).resolve().parent
OLD=HERE.parent/"tr4_s7_f2_closure_20261211"
for path in (OLD,OLD/"solver",OLD/"voltage",HERE):
    sys.path.insert(0,str(path))
from recovery import e, fresh, ns, simulate, study
from dual_sequence import configure_sequence
from native_voltage import apply
from terminal_projection import configure
import power_package

CASES={"LL_main":("2ph",False),"LL_backup":("2ph",True),
       "LLG_main":("2phg",False),"LLG_backup":("2phg",True)}
RUNTIME=HERE.parents[1]/"tmp/tr4_s7_f2_hardcap_pf"


def main():
    p=ArgumentParser(description=__doc__)
    p.add_argument("--output",default="pilot")
    p.add_argument("--guard",type=float,default=.0001)
    p.add_argument("--knee",type=float,default=0.)
    p.add_argument("--lag-ms",type=float,default=.25)
    p.add_argument("--dt",type=float,default=.0005)
    p.add_argument("--stop",type=float,default=2.4)
    p.add_argument("--cases",nargs="+",choices=CASES,default=list(CASES))
    p.add_argument("--short",action="store_true")
    p.add_argument("--fault-only",action="store_true")
    p.add_argument("--no-projection",action="store_true")
    p.add_argument("--package",action="store_true")
    p.add_argument("--lf-gate",type=float,default=.40)
    p.add_argument("--bc-gate",type=float,default=.37)
    a=p.parse_args()
    if a.package and (a.short or a.no_projection or set(a.cases)!=CASES.keys() or a.output!="final"):
        p.error("A PFD package requires the four complete final projected cases.")
    out=HERE/a.output
    out.mkdir(parents=True,exist_ok=True)
    source=e.D7/"S7_motor_cases.pfd"
    old_hash=hashlib.sha256(source.read_bytes()).hexdigest()
    with ns.engine(e.PF,RUNTIME,"S7_terminal_") as (app,pf,db):
        print("Independent PF workspace",db,flush=True)
        st, init=fresh(app,pf)
        conv, bus, ctrl, _=st[6]["ESS2"]
        block,info=configure_sequence(app,conv,bus,ctrl,a.lag_ms/1000,.40,0.,.002)
        if not a.no_projection:
            info.update(configure(block,guard=a.guard,knee=a.knee))
        ns.execute(app,pf,"Check revised source DSL",block.Check,init["commands"])
        relays=apply(app,study.build(app,st),mode="delta")
        opts=SimpleNamespace(native_delta=True,lf_gate=a.lf_gate,bc_gate=a.bc_gate,dt=a.dt,variant=a.output,
            batch=a.output,result_dir=out,controller="A1",rf=0.,limit=1.1,vfd=not a.fault_only,
            early=True,uv=None,stop=a.stop)
        records=[]
        copies=[]
        if a.package:
            def clone(project,label,log):
                name="S7_F2_"+label.upper()
                copies.append(power_package.clone(app,project,name))
                log["project_id"]=name
            opts.package_case=clone
        for label in a.cases:
            phase,refused=CASES[label]
            opts.case_label=label
            result=simulate(app,pf,st,relays,opts,phase,refused,a.short)
            result["source_sha256"]=old_hash
            result["rms_variant"]=info
            result["reference"]={"kind":"native ES2 voltage source","sole_source":True,"active_auxiliary":False,
                "phase_current_columns":[f"ESS2_{phase}_i" for phase in "ABC"],"units":"kA"}
            ns.write_json(out/(label+".json"),result)
            records.append(result)
        if a.package and all(r.get("qualified_selective_case") and r["checks"]["instantaneous_limit_pass"] for r in records):
            power_package.export(app,st[0],copies,HERE/"S7_F2_1p1In_HardCap.pfd")
        elif app.GetActiveProject():
            app.ResetCalculation()
            app.GetActiveProject().Deactivate()
    new_hash=hashlib.sha256(source.read_bytes()).hexdigest()
    assert new_hash==old_hash
    ns.write_json(out/"verification.json",dict(source_sha256=new_hash,model=info,source_unchanged=True,cases={
         r["case"]:dict(quality=r.get("quality"),end_s=r.get("end_s"),error=r.get("error"),
             closed_loop=r.get("qualified_selective_case"),phases_capped=r.get("checks",{}).get("instantaneous_limit_pass"),
             max_A=r.get("checks",{}).get("phase_current_max_all_A"),switches=r.get("confirmed_switches"),
             numeric=r.get("numerical_by_stage")) for r in records}))
    print("Summary",out/"verification.json",flush=True)
    if a.package and not all(r.get("qualified_selective_case") and r["checks"]["instantaneous_limit_pass"] for r in records):
        raise SystemExit("PFD not exported: all four hard-cap criteria must pass.")


if __name__=="__main__":
    main()
