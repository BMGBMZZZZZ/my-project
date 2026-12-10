"""T4 12/11 evidence. Run with the PF 2024 CPython, from a fresh copy of the archived DB."""
import argparse
import csv
import json
import os
import shutil
import sys
from pathlib import Path


HERE = Path(__file__).resolve().parent
OLD = HERE.parent / "tr4_t4_followup"
RUN = OLD / "run_20261210_142611_932075"
sys.path.insert(0, str(OLD))
from pfd_replay import SCRIPTS, active_project, digest, file_hashes, load, save


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as fp:
        yield from csv.DictReader(fp)


def line_readback(ctx, folder):
    from controlled_state import ControlledState, checked
    state = ControlledState(ctx)
    events = ("NONE", "OUT_LINE_STATION_I", "OUT_LINE_STATION_II")
    lines = ("LINE_STATION_I", "LINE_STATION_II")
    prior = {(r["section_id"], r["mode_id"], r["event_id"], r["branch_id"]):r["loading_percent"]
             for r in read_rows(RUN / "pkg2/exports/pkg2_branch.csv")
             if r["branch_id"] in lines and r["event_id"] in events}
    screening = {(r["section_id"], r["mode_id"], r["event_id"]):r
                 for r in read_rows(RUN / "contingency_research/case_screen.csv") if r["event_id"] in events}
    rows = []
    try:
        for m in ctx.read("modes.csv"):
            for s in ctx.read("sections.csv"):
                for event in events:
                    key = (s["section_id"], m["mode_id"], event)
                    scr = screening[key]
                    state.prepare(m,s,event)
                    valid = state.solve()
                    for name in lines:
                        o = state.o[name]
                        active = not o.outserv and o.IsEnergized() == 1
                        row = dict(zip(("section","mode","event"),key),line=name, in_service=int(active),
                                   ldf_valid=int(valid),dispatch_match=scr["dispatch_matches_mode"],
                                   topology_allowed=scr["topology_allowed"],engine_selected=scr["engine_adopted"])
                        archived = prior[key+(name,)]
                        row["archived_loading_pct"] = "" if archived in ("NA","") else float(archived)
                        for side in (1,2):
                            for q,unit in (("P","MW"),("Q","Mvar"),("I","kA")):
                                row[f"{q}{side}_{unit}"] = checked(o,f"m:{q}:bus{side}",unit) if active and valid else ""
                        row["loading_pct"] = checked(o,"c:loading","%") if active and valid else ""
                        rows.append(row)
    finally:
        state.close()
    with (folder / "line_end_flows.csv").open("w",encoding="utf-8-sig",newline="") as fp:
        w=csv.DictWriter(fp, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    assert len(rows)==1260 and all(r["ldf_valid"] for r in rows)


def rms_readback(ctx, folder):
    from controlled_state import ControlledState
    app = ctx.app
    state = ControlledState(ctx)
    project = app.GetActiveProject()
    info = {"api_interface_setting":app.GetInterfaceVersion(),"models":{},"tests":[]}
    for klass in ("ElmComp","ElmDsl","ElmGenstat","ElmSym","ElmAsm","ElmRelay","ElmLod","EvtSwitch"):
        info["models"][klass] = [obj.loc_name for obj in project.GetContents("*."+klass,1)]
    win = app.GetOutputWindow()
    for mid,sec in (("T4-M19","S003"),("T4-M21","S006")):
        record = {"mode":mid,"section":sec,"purpose":"unperturbed solver availability"}
        info["tests"].append(record)
        try:
            state.prepare(next(r for r in ctx.read("modes.csv") if r["mode_id"]==mid),
                          next(r for r in ctx.read("sections.csv") if r["section_id"]==sec))
            record["ldf_valid"]=state.solve()
            if not record["ldf_valid"]:
                continue
            inc = app.GetFromStudyCase("ComInc")
            sim = app.GetFromStudyCase("ComSim")
            inc.iopt_sim="rms"
            record["simulation_mode"]=inc.iopt_sim
            assert record["simulation_mode"]=="rms"
            inc.tstart=0.0
            sim.tstop=0.1
            record["requested_stop_s"]=sim.tstop
            result=app.GetActiveStudyCase().CreateObject("ElmRes", "RouteRMS_"+mid)
            inc.p_resvar=result
            term=state.o["BUS_LOAD_10_I"]
            assert result.AddVariable(term,"m:u")==0
            win.Clear()
            record["initial_rc"]=inc.Execute()
            record["initial_output"]=list(win.GetContent() or [])
            if record["initial_rc"]==0:
                win.Clear()
                record["sim_rc"]=sim.Execute()
                record["sim_output"]=list(win.GetContent() or [])
                if record["sim_rc"]==0:
                    result.Load()
                    try:
                        n=result.GetNumberOfRows()
                        col=result.FindColumn(term,"m:u")
                        assert n>=2 and col>=0
                        last_time=result.GetValue(n-1,-1)
                        last_voltage=result.GetValue(n-1,col)
                        assert last_time[0]==last_voltage[0]==0 and abs(last_time[1]-sim.tstop)<1e-6
                        record.update(rows=n,verified_last_time_s=last_time[1],final_voltage_pu=last_voltage[1])
                    finally:
                        result.Release()
        except Exception as error:
            record["error"]=str(error)
            record["last_output"]=list(win.GetContent() or [])
        finally:
            save(folder/"rms_probe.json",info)
    state.close()


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("target",choices=["station_lines","rms"])
    args=ap.parse_args()
    folder=HERE/args.target
    folder.mkdir(exist_ok=True)
    ledger=load(RUN/"runs.json")
    db=RUN/"import/workdb"
    assert file_hashes(db)==ledger["packages"]["import"]["database_sha256"]
    assert digest(Path(ledger["archive"]))==ledger["archive_sha256"]
    root=Path(ledger["pf"]["pf_root"])
    with os.add_dll_directory(str(root)):
        sys.path[:0]=[str(root/"Python/3.10"),str(SCRIPTS)]
        os.environ["PATH"]=str(root)+os.pathsep+os.environ["PATH"]
        import powerfactory
        from pf_common import Context, Interface
        # PF keeps database files open until Python exits. Keep the run copy as audit evidence.
        import tempfile
        stage=Path(tempfile.mkdtemp(prefix="db_",dir=folder))
        workspace=stage/"workdb"
        shutil.copytree(db,workspace)
        cfg=load(RUN/"pkg2/interface.json")
        cfg["paths"].update(workspace=str(workspace),exports=str(stage))
        save(stage/"interface.json",cfg)
        app=powerfactory.GetApplicationExt(None,None,f'/general.workspacedirectory "{workspace}"')
        assert Path(app.GetWorkspaceDirectory()).resolve()==workspace
        active_project(app,cfg)
        ctx=Context("pkg2",Interface(str(stage/"interface.json")),app)
        (line_readback if args.target=="station_lines" else rms_readback)(ctx,folder)
        assert file_hashes(db)==ledger["packages"]["import"]["database_sha256"]
        save(folder/"run_evidence.json",{"archive_sha256":ledger["archive_sha256"],"source_db_intact":True,
             "script_sha256":digest(Path(__file__)),"api_interface_setting":app.GetInterfaceVersion(),"run":stage.name})


if __name__=="__main__":
    main()
