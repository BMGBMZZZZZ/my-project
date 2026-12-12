"""Read-only availability probe in a disposable PowerFactory workspace."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
SOURCE = ROOT / "outputs/tr4_archive/TR4-PF-v0.11-2026-12-11/inputs/T4/TR4_T4_PF2024_IEC018.pfd"
PF = Path(os.environ.get("PF_ROOT", r"D:\Program Files\DIgSILENT\PowerFactory 2024"))
sys.path.insert(0, str(PF / "Python/3.10"))

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def engine(workspace):
    import powerfactory
    app = powerfactory.GetApplicationExt(None, None, f'/general.workspacedirectory "{workspace}"')
    assert app and Path(app.GetWorkspaceDirectory()).resolve() == workspace
    return app, powerfactory

def activate(app):
    user = app.GetCurrentUser()
    command = user.CreateObject("ComPfdimport", "T4_Input")
    command.g_file = str(SOURCE)
    command.g_target = user
    command.activatePrj = 0
    assert command.Execute() == 0
    project, = user.GetContents("*.IntPrj", 1)
    assert project.Activate() == 0
    case = app.GetActiveStudyCase()
    if not case:
        case, = project.GetContents("*.IntCase",1)
        assert case.Activate() == 0
    return project,case

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    before=sha(SOURCE)
    with os.add_dll_directory(str(PF)):
        os.environ["PATH"]=str(PF)+os.pathsep+os.environ["PATH"]
        app,pf=engine(Path(tempfile.mkdtemp(prefix="T4_Step78_")).resolve())
        project,case=activate(app)
        def inventory(cl):
            return [x.loc_name for x in project.GetContents("*."+cl,1)]
        o=app.GetFromStudyCase("ComShc")
        data=dict(project=project.loc_name,active_case=case.loc_name,
            calc_commands=[obj.GetClassName() for obj in case.GetContents("*.Com*",0)],
            scenario=inventory("IntScenario"),terminals=inventory("ElmTerm"),couplers=inventory("ElmCoup"),
            existing_relays=inventory("ElmRelay"),source_sha256=before,
            pf_version=pf.__version__ if hasattr(pf,'__version__') else "PowerFactory 2024",
            workspace_isolated=True,short_circuit_available=bool(o))
        assert sha(SOURCE)==before
        (HERE/"probe_pf.json").write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        print(data,flush=True)
if __name__=="__main__":
    main()
