"""Export a reproducible 35 kV single-phase earth fault research copy."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scan_ground import (
    AllModes, HERE, PF, SOURCE, apply_neutral, configure_relays, engine,
    make_events, nominal, output, sha, switch_confirmed, trace_point,
)

PACKAGE=HERE/"T4_35kV_NGR_Study.pfd"
NAME="T4_35kV_NGR_Study"


def build(app):
    bank=AllModes(app)
    config=configure_relays(bank)
    bank.prepare("M19","S003","iec_min",None)
    original={k:{a:bank.o[k].GetAttribute(a) for a in ("R0","X0","Re","Xe","ignd")} for k in bank.state.rows["earthing_transformer"]}
    neutral=apply_neutral(bank,"res_400A","BUS_NEW_35_I",original)
    assert bank.solve("iec_min")
    for tag,relay in config.items():
        relay.set_delay(nominal(tag,1))
    bank.configure("iec_min","0.50","LG",protect=True)
    _,events=make_events(bank)
    event=events.CreateObject("EvtShc","StationCircuitI_EarthFault")
    event.p_target=bank.target("0.50")
    event.i_shc=2
    event.time=0.
    assert app.GetActiveScenario().Save() in (0,None)
    app.WriteChangesToDb()
    user=app.GetCurrentUser()
    assert bank.project.Deactivate()==0
    copy=user.AddCopy(bank.project,NAME)
    assert copy and copy.Activate()==0
    if copy.HasExternalReferences(1,1):
        pack=user.CreateObject("SetExtref","PackT4Earth")
        for key in ("consConfig","consGlobalLib","consUserLib","consOtherGlobal","consUser","consOtherUsers","consOtherProject","remVariants"):
            pack.SetAttribute(key,1)
        pack.typesOnly=0
        assert pack.PackExternalReferences(pack)==0 and not copy.HasExternalReferences(1,1)
    assert copy.Deactivate()==0
    exp=user.CreateObject("ComPfdexport","ExportT4Earth")
    exp.g_file=str(PACKAGE)
    exp.g_objects=[copy]
    exp.exportCurrentState=1
    exp.exportExternalFiles=1
    assert exp.Execute()==0 and PACKAGE.stat().st_size
    output("model_export.json",dict(name=NAME,sourced=sha(SOURCE),pfd_sha=sha(PACKAGE),neutral=neutral,fault_event_code=2))
    print(PACKAGE.name,PACKAGE.stat().st_size,flush=True)


def verify(app,pf):
    user=app.GetCurrentUser()
    imp=user.CreateObject("ComPfdimport","ImportT4Earth")
    imp.g_target=user
    imp.g_file=str(PACKAGE)
    imp.activatePrj=0
    assert imp.Execute()==0
    project,=user.GetContents(NAME+".IntPrj",0)
    assert project.Activate()==0
    scenario,=project.GetContents("T4_T4-M19.IntScenario",1)
    if app.GetActiveScenario()!=scenario:
        assert scenario.Activate() in (0,None)
    assert app.GetFromStudyCase("ComLdf").Execute()==0
    t=app.GetFromStudyCase("ComShctrace")
    earth,=t.p_event.GetContents("*.EvtShc",0)
    assert earth.i_shc==2
    midpoint=earth.p_target
    bank=SimpleNamespace(app=app,target=lambda _:midpoint)
    config={r.loc_name:SimpleNamespace(relay=r) for r in project.GetContents("*.ElmRelay",1) if r.GetParent().GetClassName()=="StaCubic"}
    assert len(config)==12
    assert not project.GetContents("*.EvtSwitch",1)
    detail=trace_point(bank,pf,config,t,t.p_event,"0.50","LG")
    assert detail["code"]==0 and detail["initial_event"]==2
    observed={}
    for label in config:
        for device in {device for step in detail["steps"] for device in step["relay"][label]["switches"]}:
            value=switch_confirmed(detail["steps"],label,device)
            if value is not None:
                observed[device]=value
    assert set(observed)=={"CB_ST35_NEW","CB_ST35_LOAD"} and all(abs(v-.115)<1e-6 for v in observed.values()),observed
    output("model_reimport.json",dict(package_sha=hashlib.sha256(PACKAGE.read_bytes()).hexdigest(),
                                     event_code=2,contact_s=observed,trace=detail))
    print("Clean DB verified",observed,flush=True)


if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    source=sha(SOURCE)
    with os.add_dll_directory(str(PF)):
        os.environ["PATH"]=str(PF)+os.pathsep+os.environ["PATH"]
        app,pf=engine(Path(tempfile.mkdtemp(prefix="T4_NGR_Package_")).resolve())
        verify(app,pf) if "--verify" in sys.argv else build(app)
    assert sha(SOURCE)==source
