import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

parser=argparse.ArgumentParser()
parser.add_argument("pf",type=Path)
parser.add_argument("pfd",type=Path)
parser.add_argument("runtime",type=Path)
args=parser.parse_args()
root=args.pf.resolve()
db=Path(tempfile.mkdtemp(prefix="d7_readback_",dir=args.runtime.resolve()))
os.environ["PATH"]=str(root)+os.pathsep+os.environ["PATH"]
with os.add_dll_directory(str(root)):
    sys.path.insert(0,str(root/"Python/3.10"))
    import powerfactory as pf
    app=pf.GetApplicationExt(None,None,f'/general.workspacedirectory "{db}"')
    assert app and Path(app.GetWorkspaceDirectory()).resolve()==db.resolve()
    user=app.GetCurrentUser()
    cmd=user.CreateObject("ComPfdimport","D7_readback")
    cmd.g_file=str(args.pfd.resolve())
    cmd.g_target=user
    cmd.activatePrj=0
    rc=cmd.Execute()
    assert rc==0
    projects=user.GetContents("S7_D7_*.IntPrj",0)
    assert len(projects)==12
    inventory=[]
    for project in sorted(projects,key=lambda prj:prj.loc_name):
        assert app.ActivateProject(project.loc_name)==0
        machines=app.GetCalcRelevantObjects("D7_Motor_*.ElmAsm")
        assert len(machines)==2 and all(o.typ_id.pgn>0 for o in machines)
        inventory.append(dict(project=project.loc_name,motors=[o.loc_name for o in machines],
                              shaft_power_kw=[o.typ_id.pgn for o in machines]))
        project.Deactivate()
    proof=dict(import_rc=rc,project_count=len(projects),inventory=inventory)
    args.pfd.with_name("pfd_readback.json").write_text(json.dumps(proof,indent=2),encoding="utf-8")
    print("Verified PFD import and 12 project inventories",flush=True)

