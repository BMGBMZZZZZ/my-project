"""建立图 5.2-7 电动机研究工作库，验证潮流和无扰动正序 RMS。"""
import argparse
import importlib.util
from itertools import product
import json
import math
import os
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from study_io import write_csv, write_json

POWER_FACTOR = 0.92
EFFICIENCY = 0.91
DELIVERED_TYPE = "interlock/rms_20261210_180401_826203/exports/run.json"


def write(obj, name, value):
    rc = obj.SetAttribute(name, value)
    actual = obj.GetAttribute(name)
    matches = math.isclose(actual,value,rel_tol=1e-6,abs_tol=1e-8) if isinstance(value,(int,float)) else actual == value
    if rc not in (0,None) or not matches:
        raise RuntimeError(f"{obj.loc_name}.{name}: {value!r}, read {actual!r}, code {rc}")


def connect(bus, obj):
    write(obj,"bus1",bus.CreateObject("StaCubic",obj.loc_name))


def make_motor(grid, equip, bus, end, side, power_kw, tag, exponent, feeder_mw, archive_type):
    typ = equip.CreateObject("TypAsmo", f"D7_Type_{side}")
    type_fields = ("i_mode","i_trans","puSI","i_cage","frequ","nppol","ugn","cosn","effic",
                   "anend","rstr","xstr","xm","rrtrA","xrtrA","aiazn","coazn","amkzn","aslkp")
    for field in type_fields:
        write(typ,field,archive_type[field]["value"])
    write(typ,"pgn",power_kw)
    write(typ,"tag",tag)
    motor = grid.CreateObject("ElmAsm",f"D7_Motor_{side}")
    connect(bus,motor)
    for field,value in (("typ_id",typ),("i_mot",1),("pgini",power_kw/1000),("mdmex",exponent),("Jme",0.)):
        write(motor,field,value)
    load = grid.CreateObject("ElmLod",f"D7_Static_{side}")
    connect(end,load)
    remaining = feeder_mw-power_kw/1000/EFFICIENCY
    if remaining <= 0:
        raise ValueError("Motor sensitivity leaves no positive residual static load")
    write(load,"plini",remaining)
    write(load,"qlini",remaining*math.tan(math.acos(POWER_FACTOR)))
    return motor, typ, load


def run_case(app, pf, builder, case_id, share, tag, exponent, archetype):
    project, buses, lines, sources, _ = builder.build(app,"S7",case_id)
    network, = [g for g in app.GetCalcRelevantObjects("*.ElmNet") if g.loc_name == case_id]
    equip = app.GetProjectFolder("equip")
    feeder_mw = math.sqrt(3)*10.5*245.7/1000*POWER_FACTOR
    motor_kw = 2500. if share == "base" else float(share)*feeder_mw*EFFICIENCY*1000
    # Keep the assessment within the island and provide a voltage reference at the original ES2 terminal.
    for name, obj in sources.items():
        write(obj,"ip_ctrl",0)
        write(obj,"outserv",int(name != "ESS1"))
    ess1 = sources["ESS1"]
    write(ess1,"pgini",feeder_mw)
    ref = network.CreateObject("ElmXnet","D7_ES2_RMS_reference")
    connect(buses["ESS2"],ref)
    write(ref,"usetp",1.0)
    write(ref,"bustp","SL")
    devices = [make_motor(network,equip,buses[f"F{i}"],buses[f"X{i}"],i,motor_kw,tag,exponent,
                          feeder_mw,archetype) for i in (1,2)]
    ldf, inc, sim = [app.GetFromStudyCase(key) for key in ("ComLdf","ComInc","ComSim")]
    case = app.GetActiveStudyCase()
    result = case.CreateObject("ElmRes","D7_no_disturbance")
    channels = [(buses[f"F{i}"],"m:u",f"feeder{i}_u_pu") for i in (1,2)]
    for i,(motor,typ,load) in enumerate(devices,1):
        channels.extend([(motor,"s:speed",f"motor{i}_speed_pu"),(motor,"m:I:bus1",f"motor{i}_i_ka")])
    for private,obj in (("iopt_sim","rms"),("iopt_net","sym"),("dtgrd",0.005),("tstart",0.),
                        ("iopt_adapt",0),("p_resvar",result)):
        write(inc,private,obj)
    write(sim,"tstop",1.)
    for object_,variable,_ in channels:
        if result.AddVariable(object_,variable) not in (0,None):
            raise RuntimeError(f"D7 channel registration failed for {object_.loc_name}:{variable}")
    win = app.GetOutputWindow()
    status = []
    for name, command in (("ComLdf",ldf),("ComInc",inc),("ComSim",sim)):
        win.Clear()
        rc = command.Execute()
        errors = list(win.GetContent(pf.OutputWindow.MessageType.Error) or [])
        warnings = list(win.GetContent(pf.OutputWindow.MessageType.Warn) or [])
        status.append(dict(command=name,rc=rc,errors=errors,warnings=warnings))
        if rc or errors or (name=="ComLdf" and not app.IsLdfValid()):
            raise RuntimeError(status)
    result.Load()
    indices = [result.FindColumn(obj,var) for obj,var,_ in channels]
    assert min(indices) >= 0
    assert result.GetNumberOfRows() >= 2
    rows = []
    for i in range(result.GetNumberOfRows()):
        data = {"case":case_id}
        for col,key in [(-1,"time_s")]+[(j,c[2]) for j,c in zip(indices,channels)]:
            rc,value = result.GetValue(i,col)
            assert not rc and math.isfinite(value)
            data[key]=value
        rows.append(data)
    result.Release()
    voltage_change = max(max(r[k] for r in rows)-min(r[k] for r in rows) for k in ("feeder1_u_pu","feeder2_u_pu"))
    speed_change = max(max(r[k] for r in rows)-min(r[k] for r in rows) for k in ("motor1_speed_pu","motor2_speed_pu"))
    entry = dict(case=case_id, requested_share=share, motor_shaft_kw=motor_kw,
                 nominal_electrical_share=motor_kw/1000/EFFICIENCY/feeder_mw,
                 shaft_inertia_time_s=tag, torque_speed_exponent=exponent,
                 J_kgm2=devices[0][1].J, equivalent_static_load_mw=devices[0][2].plini,
                 reference="ES2 terminal voltage reference (ElmXnet); ES1 scheduled", feeder_dispatch_mw=feeder_mw,
                 feeder1_initial_pu=rows[0]["feeder1_u_pu"], feeder2_initial_pu=rows[0]["feeder2_u_pu"],
                 motor1_initial_speed_pu=rows[0]["motor1_speed_pu"], motor2_initial_speed_pu=rows[0]["motor2_speed_pu"],
                 last_time_s=rows[-1]["time_s"], max_voltage_span_pu=voltage_change,
                 max_speed_span_pu=speed_change, accepted=(rows[-1]["time_s"] >= 0.999 and
                     voltage_change <= 1e-4 and speed_change <= 1e-4), commands=status)
    assert app.CommitTransaction() in (0,None)
    project.Deactivate()
    return rows, entry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pf_root",type=Path)
    parser.add_argument("archive",type=Path)
    parser.add_argument("cases_project",type=Path)
    parser.add_argument("workflow_project",type=Path)
    parser.add_argument("runtime",type=Path)
    parser.add_argument("--base-only",action="store_true")
    parser.add_argument("--output",type=Path,default=HERE)
    args = parser.parse_args()
    environment = args.pf_root.resolve()
    os.environ["POWERFACTORY_HOME"] = str(environment)
    os.environ["PATH"] = str(environment)+os.pathsep+os.environ["PATH"]
    spec = importlib.util.spec_from_file_location("s7_native_builder",args.archive/"schemes_pf/run_native.py")
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    builder.INPUT = args.workflow_project
    builder.CASES = args.cases_project
    archived_motor = json.loads((args.archive/DELIVERED_TYPE).read_text(encoding="utf-8-sig"))
    motor_type = {**archived_motor["native_type"],**archived_motor["rms_equivalent"],**archived_motor["effective_type"]}
    args.runtime.mkdir(exist_ok=True,parents=True)
    db = Path(tempfile.mkdtemp(prefix="d7_",dir=args.runtime.resolve()))
    rows, entries = [], []
    with os.add_dll_directory(str(environment)):
        sys.path.insert(0,str(environment/"Python/3.10"))
        import powerfactory as pf
        app = pf.GetApplicationExt(None,None,f'/general.workspacedirectory "{db}"')
        assert app and Path(app.GetWorkspaceDirectory()).resolve() == db.resolve()
        for share,tag,exponent in product(("base",) if args.base_only else ("base","0.3","0.9"),
                                          (1.,) if args.base_only else (1.,3.), (0.,) if args.base_only else (0.,2.)):
            model = f"S7_D7_{share.replace('.','p')}_J{int(tag)}_N{int(exponent)}"
            try:
                trace, outcome = run_case(app,pf,builder,model,share,tag,exponent,motor_type)
                rows.extend(trace)
            except (AssertionError, RuntimeError, ValueError) as exc:
                outcome = dict(case=model, accepted=False, error=repr(exc))
                active = app.GetActiveProject()
                if active:
                    active.Deactivate()
            entries.append(outcome)
            print(outcome["case"],outcome["accepted"],outcome.get("error",""),flush=True)
        if not args.base_only and all(r["accepted"] for r in entries):
            projects = [o for o in app.GetCurrentUser().GetContents("S7_D7_*.IntPrj",0)]
            if len(projects) != len(entries):
                raise RuntimeError(f"Expected {len(entries)} independent study projects, found {len(projects)}")
            command = app.GetCurrentUser().CreateObject("ComPfdexport","TR4_D7_export")
            output_file = (args.output/"S7_motor_cases.pfd").resolve()
            write(command,"g_file",str(output_file))
            write(command,"g_objects",projects)
            rc=command.Execute()
            assert rc == 0 and output_file.is_file() and output_file.stat().st_size > 0
            print(f"Exported {len(projects)} PF projects to {output_file.name}, rc={rc}",flush=True)
    suffix = "_probe" if args.base_only else ""
    if rows:
        write_csv(args.output/f"no_disturbance_traces{suffix}.csv",rows)
    write_json(args.output/f"verification{suffix}.json",dict(
        workspace=str(db),planned=len(entries),accepted=sum(r["accepted"] for r in entries),cases=entries))
    if not all(r["accepted"] for r in entries):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
