# -*- coding: utf-8 -*-
"""包 6 静态电压稳定。首次交接时未在 PowerFactory 中运行过，实际状态见运行证据。
PowerFactory functions: PV curves and balanced Load Flow. Licences: Transmission Network Tools, Scripting and Automation.
"""
from contextlib import ExitStack
import json
from pathlib import Path
from pf_common import Stop, main
from pv_freeze import frozen_operating_point
from pv_native_scan import take_curve
from controlled_state import ControlledState


def body(ctx):
    network=ControlledState(ctx)
    stations={r["bus_id"]:ctx.obj(r["bus_id"]) for r in network.tables["bus"] if r["role"]=="station_main"}
    folder=Path(ctx.exports)
    command=ctx.cmd("pv_curves")
    rows=[]
    evidence={"project":ctx.app.GetActiveProject().GetFullName(),"case":ctx.app.GetActiveStudyCase().GetFullName(),
              "grid":network.grid.GetFullName(),"command":command.GetFullName(),
              "stations":{key:o.GetFullName() for key,o in stations.items()},"cells":rows}
    plan=[(mode,section) for mode in ctx.read("modes.csv") for section in ctx.read("sections.csv")
          if mode["pcc"]=="ISLAND" or section["availability_matched"]!="NONE"]
    evidence["planned"]=len(plan)
    try:
        with ExitStack() as streams:
            fc,wc=ctx.writer("pkg6_pv.csv")
            streams.enter_context(fc)
            fn,wn=ctx.writer("pkg6_nose.csv")
            streams.enter_context(fn)
            for mode,section in plan:
                key={"mode_id":mode["mode_id"],"section_id":section["section_id"]}
                network.prepare(mode,section)
                if not network.solve():
                    raise Stop("PV 扫描的受控基态潮流未收敛或无效",[str(key),str(network.last)])
                snapshot=network.snapshot()
                voltage={name:snapshot["bus"][name] for name in stations if snapshot["bus"][name] is not None}
                connected={name:stations[name] for name in voltage}
                with frozen_operating_point(ctx,network.ids,network.ldf,section,mode["references"],voltage,
                                            list(network.sharing.values()) + list(network.secondary.values())) as point:
                    frozen_voltage,demand,control=point
                    take_curve(ctx,key,command,connected,frozen_voltage,demand,wc,wn,rows)
                    rows[-1].update(control)
                fc.flush()
                fn.flush()
                with (folder/"pv_progress.jsonl").open("a",encoding="utf-8") as trace:
                    trace.write(json.dumps(rows[-1],ensure_ascii=False)+"\n")
    finally:
        network.close()
        evidence["released_scenario"]=ctx.app.GetActiveScenario() is None
        (folder/"pv_run.json").write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+"\n",encoding="utf8")


if __name__=="__main__":
    raise SystemExit(main("pkg6",body))
