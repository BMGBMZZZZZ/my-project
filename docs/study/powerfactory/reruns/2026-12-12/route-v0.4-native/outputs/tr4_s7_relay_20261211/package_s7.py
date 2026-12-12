from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
from s7base import *
PACKAGE=HOME/'S7_Relay_RMS.pfd'
CASES={'X1_all':'FX1','X1_FX1':'LF1','F2_all':'LF2','F2_LF2':'BC10','normal_all':None}
def duplicate(app,p,name):
    assert name in CASES
    app.ResetCalculation()
    app.WriteChangesToDb()
    assert p.Deactivate()==0
    user=app.GetCurrentUser()
    clone=user.AddCopy(p,'S7_RMS_'+name)
    assert clone and clone.loc_name=='S7_RMS_'+name
    assert clone.Activate()==0
    if clone.HasExternalReferences(1,1):
        options=user.CreateObject('SetExtref','Pack_'+name)
        for key in ('consConfig','consGlobalLib','consUserLib','consOtherGlobal','consUser','consOtherUsers','consOtherProject','remVariants'):
            options.SetAttribute(key,1)
        options.typesOnly=0
        assert clone.PackExternalReferences(options)==0
        assert not clone.HasExternalReferences(1,1)
    assert not clone.GetContents('*.EvtSwitch',1)
    assert clone.Deactivate()==0
    assert p.Activate()==0
    return clone
def export(app,projects):
    user=app.GetCurrentUser()
    p=app.GetActiveProject()
    if p:assert p.Deactivate()==0
    exp=user.CreateObject('ComPfdexport','Export_S7_RMS')
    staging=HOME/'S7_Relay_RMS.new.pfd'
    exp.g_objects=list(projects)
    exp.g_file=str(staging)
    exp.exportCurrentState=1
    exp.exportExternalFiles=1
    assert exp.Execute()==0 and staging.stat().st_size>0
    staging.replace(PACKAGE)
    print('exported',PACKAGE.name,PACKAGE.stat().st_size,flush=True)
def first(seq,flag):
    return next((x['time_s'] for x in seq if flag(x)),None)
def run_import(app,pf):
    user=app.GetCurrentUser()
    assert not user.GetContents('S7_RMS_*.IntPrj',0), 'Use an empty test library'
    imp=user.CreateObject('ComPfdimport','Read_S7_RMS')
    imp.g_target=user;imp.g_file=str(PACKAGE);imp.activatePrj=0
    assert imp.Execute()==0
    projects=user.GetContents('S7_RMS_*.IntPrj',0)
    result=dict(pfd=PACKAGE.name,sha256=hashlib.sha256(PACKAGE.read_bytes()).hexdigest(),cases={})
    assert sorted(x.loc_name for x in projects)==sorted('S7_RMS_'+n for n in CASES),[x.GetFullName() for x in projects]
    for proj in projects:
        assert proj.Activate()==0
        name=proj.loc_name[len('S7_RMS_'):]
        expected=CASES[name]
        relays={x.loc_name[2:]:x for x in proj.GetContents('R_*.ElmRelay',1) if x.GetParent().GetClassName()=='StaCubic'}
        assert set(relays)=={'FX1','LF1','LF2','BC10'},list(relays)
        inc=app.GetFromStudyCase('ComInc')
        sim=app.GetFromStudyCase('ComSim')
        ev=inc.p_event
        events=[(o.GetClassName(),o.loc_name,o.time) for o in ev.GetContents('*',0)]
        assert sorted(o[0] for o in events)==([] if not expected else ['EvtLod','EvtLod','EvtShc']),events
        assert all(q.i_shc==0 for q in ev.GetContents('*.EvtShc',1))
        assert not proj.GetContents('*.EvtSwitch',1)
        rec=result['cases'][name]=dict(events=events,case=app.GetActiveStudyCase().loc_name,commands=[],relay_status={},times={},tstop=sim.tstop,step=inc.dtgrd)
        ch=[]
        for tag,r in relays.items():
            logic,=r.GetContents('Output Logic.RelLogdip',1)
            cb=logic.pBreaker
            assert not r.outserv or name.endswith('_'+tag)
            rec['relay_status'][tag]=dict(disabled=int(r.outserv),breaker=cb.loc_name,delay=logic.Tbrkopen)
            if not r.outserv:ch.append((r,'s:yout',tag+'_relay_syout'))
            ch.append((cb,'m:closed',tag+'_cb_mclosed'))
        for label,cmd in [('ComLdf',app.GetFromStudyCase('ComLdf')),('ComInc',inc),('ComSim',sim)]:
            ns.execute(app,pf,label,cmd.Execute,rec['commands'])
        rec['generated_switches']=[dict(time=o.time,target=o.p_target.loc_name if o.p_target else None) for o in ev.GetContents('*.EvtSwitch',1)]
        sheet=inc.p_resvar
        wave=ns.read_wave(sheet,ch)
        assert abs(wave[-1]['time_s']-sim.tstop)<1e-6
        with (HOME/'evidence'/(name+'.csv')).open(encoding='utf-8-sig',newline='') as fp:
            orig=[{k:float(v) for k,v in row.items()} for row in csv.DictReader(fp)]
        for o,v,key in ch:
            fn=(lambda row:row[key]<.5) if 'closed' in key else (lambda row:row[key]>.5)
            t=first(wave,fn);ref=first(orig,fn)
            rec['times'][key]=dict(imported=t,original=ref)
            assert (t is None)==(ref is None) and (t is None or abs(t-ref)<1e-6),(name,key,t,ref)
            assert (t is not None)==(expected==key.split('_')[0]),(name,key,t)
        assert not any('不收敛' in msg or 'not converg' in msg.lower() for rec2 in rec['commands'] for msg in rec2['warnings'])
        rec['verified']=True
        print('import OK',name,flush=True)
        ns.write_json(HOME/'reimport.json',result)
        app.ResetCalculation()
        assert proj.Deactivate()==0
    assert len(result['cases'])==len(CASES)
    return result
if __name__=='__main__':
    with begin() as (app,pf,db):run_import(app,pf)
