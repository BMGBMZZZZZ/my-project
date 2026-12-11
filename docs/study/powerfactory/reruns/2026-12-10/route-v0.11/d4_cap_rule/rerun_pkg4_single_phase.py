"""在补充 10 kV 电容的独立工作库中，按包 4 原始键复跑单相接地。"""
import argparse
import json
from pathlib import Path
import sys

HERE=Path(__file__).resolve().parent
sys.path[:0]=[str(HERE),str(HERE.parent)]
from run_native import add_ground_shunts, native_context
from study_io import write_csv, write_json


def run(ctx, pf, prior, output, pfd_hash):
    from controlled_state import write
    from pkg3_qds import find_grid
    import pkg4_short_circuit as original

    archive = {}
    with (prior/"pkg4/exports/pkg4_fault_evidence.jsonl").open(encoding="utf-8-sig") as handle:
        for line in handle:
            row=json.loads(line)
            if row["fault_type"] == "spgf":
                key=tuple(row[k] for k in original.KEYS)+(row["choice"],)
                if key in archive:
                    raise ValueError(f"Duplicate original package 4 key: {key}")
                archive[key]=row
    ids=original.build_ids(ctx)
    grid=find_grid(ctx)
    ctx.require(ids,grid)
    caps=add_ground_shunts(grid,[ctx.obj(f"BUS_LOAD_10_{side}") for side in ("I","II")],write)
    modes,events,actions,groups=original.make_plan(ctx)
    voltages={r["bus_id"]:float(r["vn_kv"]) for r in ctx.read("build/bus.csv")}
    read={"ik_ka":ctx.opt("short_circuit.result_ik_ka"),"ip_ka":ctx.opt("short_circuit.result_ip_ka"),
          "i3i0_ka":ctx.opt("short_circuit.result_3i0_ka")}
    shc=ctx.cmd("short_circuit")
    window=ctx.app.GetOutputWindow()
    machine=original.Case(ctx,shc,"D4 package 4 machine settings")
    rows, issues, keys=[],[],set()
    try:
        original.check_machine_reactances(ctx,machine)
        for mid,choices in groups.items():
            scenario=original.scenario(ctx,mid)
            assert scenario.Activate()==0 and ctx.app.GetActiveScenario()==scenario
            try:
                for info,points in choices:
                    eid,case,choice=info["event_id"],info["case"],info["choice"]
                    work=original.Case(ctx,shc,f"D4 {mid}/{eid}/{case}/{choice}")
                    states,out=original.switch_state(ctx,ids,modes[mid],events[eid],actions[mid,eid],info)
                    area=original.grid_connected_points(ctx,states,out)
                    complete=[bus for bus in points if voltages[bus]==10 or bus in area]
                    try:
                        original.apply_state(work,ctx,ids,states,out)
                        boundary=original.warning_boundary(ctx,events[eid],states)
                        for method, locations in (("IEC60909-2016",points),("complete_nominal_prefault",complete)):
                            original.method_options(work,ctx,shc,method,case,"spgf")
                            for bus in locations:
                                key=(mid,eid,bus,"spgf",case,method,choice)
                                assert key in archive and key not in keys
                                keys.add(key)
                                values,gate=original.solve_one(ctx,work,shc,window,read,"spgf",bus,boundary)
                                old=archive[key]
                                row=dict(zip((*original.KEYS,"choice"),key),bus_kv=voltages[bus],
                                         ik_ka=values["ik_ka"], original_ik_ka=old["ik_ka"],
                                         i3i0_ka=values["i3i0_ka"], original_i3i0_ka=old["i3i0_ka"],
                                         native_rc=gate["rc"],valid=gate["valid"],
                                         errors=len(gate["errors"]),warnings=len(gate["warnings"]),
                                         repeat_verified="repeat_gate" in gate and values["ik_ka"]!="NA")
                                rows.append(row)
                                if row["errors"] or row["warnings"] or row["ik_ka"]=="NA":
                                    issues.append(dict(key=key,**gate))
                    finally:
                        work.restore()
            finally:
                assert scenario.Deactivate(0) in (0,None)
            print(f"Package 4 single-phase {mid}: {len(rows)} points",flush=True)
    finally:
        machine.restore()
    assert keys == archive.keys(), (len(keys),len(archive),list(archive.keys()-keys)[:2])
    changed_10=[r for r in rows if r["bus_kv"]==10 and isinstance(r["ik_ka"],float)
                and isinstance(r["original_ik_ka"],float)]
    write_csv(output/"pkg4_single_phase.csv",rows)
    report=dict(source_pfd_sha256=pfd_hash,total_rows=len(rows),
                accepted_rows=sum(r["ik_ka"]!="NA" for r in rows), rows_at_10kv=sum(r["bus_kv"]==10 for r in rows),
                accepted_10kv_pairs=len(changed_10),changed_10kv_pairs=sum(
                    abs(r["ik_ka"]-r["original_ik_ka"])>1e-6 for r in changed_10),
                ground_capacitance_uf=[float(c.ccap) for c in caps],issues=issues)
    write_json(output/"pkg4_single_phase_verification.json",report)
    print({k:v for k,v in report.items() if k!="issues"},flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("replay_dir",type=Path)
    parser.add_argument("runtime",type=Path)
    parser.add_argument("--output",type=Path,default=HERE)
    args=parser.parse_args()
    with native_context(args.replay_dir.resolve(),args.runtime.resolve(),"pkg4") as (ctx,pf,prior,pfd_digest):
        run(ctx,pf,prior,args.output,pfd_digest)


if __name__=="__main__":
    main()
