"""在独立 PowerFactory 库中检查共享 DSL 方程和原生模板接口。"""
import argparse
import os
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
from study_io import write_json

INPUTS = "ur,ui,p_meas,q_meas"
OUTPUTS = "u1r_in,u1i_in,speed,f_hz,trip"
STATES = "th,wp,wf,pp,qq,pll_ang,pll_int,low_timer,trip_mem"
PARAMS = "vsm,p0,q0,e0,th0,xl,mp,mq,H,D1,D2,wd,fn,Tp,Tq,ImaxSS,ImaxF,Utrip,Ttrip"


def create_block(app):
    model_folder = app.GetProjectFolder("blk")
    block = model_folder.CreateObject("BlkDef","TR4_REGFM_Control")
    equations = (HERE/"regfm_common.dsl").read_text(encoding="utf-8").splitlines()
    for attr,value in (("sInput",[INPUTS]),("sOutput",[OUTPUTS]),("sStates",[STATES]),
                       ("sParams",[PARAMS]),("sAddEquat",equations)):
        rc = block.SetAttribute(attr,value)
        assert rc in (0,None)
    return block


def template_interfaces(app):
    library = app.GetGlobalLibrary()
    wanted = {"Droop Controlled Converter","Virtual Synchronous Machine"}
    nodes = [t for t in library.GetContents("*.IntTemplate",1) if t.loc_name in wanted]
    detail = []
    for template in nodes:
        for comp in template.GetContents("*.ElmComp",1):
            detail.append(dict(template=template.loc_name,composite=comp.loc_name,
                               frame=comp.typ_id.loc_name,objects=[
                                   [c.GetClassName(),c.loc_name] for c in comp.pelm if c is not None]))
    return detail


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pf_root",type=Path)
    parser.add_argument("runtime",type=Path)
    args=parser.parse_args()
    db=Path(tempfile.mkdtemp(prefix="d3_compile_",dir=args.runtime.resolve()))
    root=args.pf_root.resolve()
    os.environ["PATH"]=str(root)+os.pathsep+os.environ["PATH"]
    with os.add_dll_directory(str(root)):
        sys.path.insert(0,str(root/"Python/3.10"))
        import powerfactory as pf
        app=pf.GetApplicationExt(None,None,f'/general.workspacedirectory "{db}"')
        assert app and Path(app.GetWorkspaceDirectory()).resolve()==db.resolve()
        prj=app.CreateProject("TR4_REGFM_DSL_Check","TR4_REGFM_DSL_Check")
        assert prj and app.ActivateProject(prj.loc_name)==0
        block=create_block(app)
        win=app.GetOutputWindow()
        win.Clear()
        rc=block.Check()
        messages=list(win.GetContent() or [])
        write_json(HERE/"dsl_native_check.json",dict(rc=rc,output=messages,
                   input=block.sInput,output_signals=block.sOutput,templates=template_interfaces(app)))
        print("DSL BlkDef.Check",rc,flush=True)
        if rc:
            print([m.encode("ascii","backslashreplace").decode() for m in messages],flush=True)
            raise SystemExit(1)


if __name__ == "__main__":
    main()
