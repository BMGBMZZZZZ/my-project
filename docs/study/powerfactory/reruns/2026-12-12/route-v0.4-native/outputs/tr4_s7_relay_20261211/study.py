from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
from s7base import *
import package_s7 as pkg
import compare
# All changes are made in the imported, private project. Relay frames are project-local copies.
EVIDENCE=HOME/'evidence'
CONTROLS=HOME/'controls'
def write_trace(dest,wave):
    with dest.open('w',encoding='utf-8-sig',newline='') as fp:
        out=csv.DictWriter(fp,fieldnames=list(wave[0]))
        out.writeheader()
        out.writerows(wave)
def build(app,st):
    lib=app.GetGlobalLibrary()
    p,b,l,ms,ss,vs,devs,br=st
    grid=b['F1'].GetParent()
    eq=app.GetProjectFolder('equip')
    ts=eq.CreateObject('TypSwitch','CB60')
    ts.t_open=.06
    ts.Umax=12.
    tc=eq.CreateObject('TypCt','CT 500-1');tc.primtaps=[500.];tc.sectaps=[1.]
    tv=eq.CreateObject('TypVt','VT 10500-100');tv.primtaps=[10500.]
    for folder in ('Prot','ProtRelay','ProtGeneric'):
        match=lib.GetContents(folder+'.*',0)
        if not match:break
        lib=match[0]
    types={}
    for tag,name in [('FX','F50_F51 Phase overcurrent'),('LF','F50V_F51V Voltage restraint overcurrent'),('BC','F67_F50_F51 Phase directional OC')]:
        src,=lib.GetContents(name+'.TypRelay',1)
        ty=eq.AddCopy(src,'S7_'+tag)
        assert ty.GetParent()==eq and ty.typ_id.GetParent()==ty
        types[tag]=ty
    f=types['LF'].typ_id
    slots={o.loc_name:o for o in f.GetContents('*.BlkSlot',1)}
    slots['tI>'].sInput=['wstart,wands']
    wire,=[o for o in f.GetContents('*.BlkSig',1) if o.pnodto==slots['tI>'] and o.inodto==0]
    wire.pnodfrom=slots['U< (I>)']
    for group in ('LF','BC'):
        for unit in types[group].GetContents('*.TypMeasure',0):
            unit.measureVoltage=1;unit.rUnom='1-440;1'
            if unit.loc_name=='Measurement Seq':unit.measureCurrent=0
    # RelMeasure.U1 and RelUlim.Uabs are phase-to-neutral rms secondary volts.
    uvtype,=types['LF'].GetContents('*.TypUlim',0)
    uvtype.puBaseV=1
    uvtype.rUset='1-125;0.001'
    # Give the two feeder timers independent voltage and current inputs.
    uvslot=slots['U< (I>)']
    disable,=[o for o in f.GetContents('*.BlkSig',1) if o.pnodto==uvslot and o.inodto==1]
    disable.pnodfrom=f;disable.iconfrom=1;disable.inodfrom=2
    # Route the inverse undervoltage permissive to the directional stage's block input.
    ty=types['BC'];frame=ty.typ_id
    bc={o.loc_name:o for o in frame.GetContents('*.BlkSlot',1)}
    typeslots=list(ty.ptyp)
    added={}
    for name in ('Measurement Seq','U< (I>)','BlocknegLogic'):
        slot=frame.AddCopy(slots[name])
        slot.order=len(bc)
        bc[name]=slot
        source=next(t for s,t in zip(types['LF'].pblk,types['LF'].ptyp) if s.loc_name==name)
        added[name]=ty.AddCopy(source)
    ty.pblk=list(ty.pblk)+[bc[name] for name in added]
    ty.ptyp=typeslots+list(added.values())
    assert all(t and t.loc_name==o.loc_name for o,t in zip(ty.pblk[-3:],ty.ptyp[-3:]))
    bc['U< (I>)'].sInput=['wUabs']
    def connect(a,i,z,j):
        w=frame.CreateObject('BlkSig',a+str(i)+'_'+z)
        w.pnodfrom=bc[a];w.pnodto=bc[z];w.iconfrom=2;w.iconto=1;w.inodfrom=i;w.inodto=j
    for i in range(3):connect('Phase Vt',i,'Measurement Seq',i)
    connect('Measurement Seq',0,'U< (I>)',0)
    connect('U< (I>)',0,'BlocknegLogic',0)
    block,=[o for o in frame.GetContents('*.BlkSig',1) if o.pnodto==bc['I>>>'] and o.inodto==2]
    block.pnodfrom=bc['BlocknegLogic'];block.iconfrom=2;block.inodfrom=0
    rels={}
    for tag,amp,delay in [('FX1',270,.2),('LF1',370,.4),('LF2',370,.4),('BC10',410,.6)]:
        if tag not in br:br[tag]=e.drive.breaker_for(grid,l[tag],tag+'_cut')
        cb=br[tag];cb.typ_id=ts
        cub=cb.bus1
        ct=cub.CreateObject('StaCt','CT');ct.typ_id=tc
        ct.ptapset=500.;ct.stapset=1.
        vt=cub.CreateObject('StaVt','VT');vt.typ_id=tv
        vt.ptapset=10500.;vt.stapset=100.
        r=cub.CreateObject('ElmRelay','R_'+tag)
        r.typ_id=types[tag[:2]]
        blocks={o.loc_name:o for o in r.GetContents('*',1)}
        if tag!='FX1':
            for unit in r.GetContents('*.RelMeasure',1):unit.Unom=100.
            blocks['U< (I>)'].Usetr=40./math.sqrt(3)
        for o in r.GetContents('*.RelToc',1)+r.GetContents('*.RelIoc',1):o.outserv=1
        ioc=blocks['I> (50-51)' if tag.startswith('LF') else 'I>>>']
        ioc.outserv=0;ioc.Ipsetr=amp/500.
        if tag.startswith('LF'):
            blocks['tI>'].Tdelay=delay
        else:ioc.Tset=delay
        if tag=='BC10':
            ioc.idir=1
            blocks['VI angle directional'].mtau=45.
            blocks['VI angle directional'].outserv=0
            blocks['Pcosphi Qsinphi directional'].outserv=1
        rels[tag]=(r,ioc,blocks)
        assert cb==blocks['Output Logic'].pBreaker
        assert r.cctprim==500 and r.cctsec==1 and abs(ioc.Ipsetr*500-amp)<1e-4
        assert abs(blocks['Output Logic'].Tbrkopen-.06)<1e-6
        if tag!='FX1':
            assert r.cvtprim==10500 and r.cvtsec==100
            assert abs(blocks['U< (I>)'].Usetr*math.sqrt(3)-40)<.001
    return rels
def test(app,pf,st,rels,loc,block,step=.001,stop=1.4,variant='',projects=None):
    folder=CONTROLS if variant else EVIDENCE
    folder.mkdir(parents=True,exist_ok=True)
    p,b,l,ms,ss,vs,devs,br=st
    app.ResetCalculation()
    for old in app.GetActiveStudyCase().GetContents('Trace_*.ElmRes',0):
        assert old.Delete() in (0,None)
    mode='A1' if loc=='F2' else 'B1'
    demand=e.adjust(st,1.,3 if mode=='A1' else 1,2,.6,.5,False)
    for tag,cb in br.items():
        cb.on_off=1
        rels[tag][0].outserv=int(tag==block)
    ev=app.GetFromStudyCase('IntEvt');ns.reset_events(ev)
    if loc:
        shc=ns.fault(ev,loc+'_fault',b[loc],.5,0)
        shc.R_f=0.
        for i in (() if variant=='fault_only' else (1,2)):
            evl=ev.CreateObject('EvtLod','VFD'+str(i))
            evl.time,evl.p_target,evl.dP,evl.dQ=.5075,vs[i],-100.,-100.
    name=(loc or 'normal')+'_'+(block or 'all')
    if variant:name+='_'+variant
    cmds=[]
    assert not ev.GetContents('*.EvtSwitch',1)
    assert all(o.i_shc==0 for o in ev.GetContents('*.EvtShc',1))
    log=dict(case=name,mode=mode,disabled=block,dt_s=step,stop_s=stop,demand=demand,commands=cmds,
        events=[dict(name=o.loc_name,cls=o.GetClassName(),time=o.time,target=o.p_target.loc_name) for o in ev.GetContents('*',0)],
        settings={})
    for tag,(r,ioc,bb) in rels.items():
        uv=bb.get('U< (I>)')
        cb=bb['Output Logic'].pBreaker
        cl=cb.bus1
        log['settings'][tag]=dict(name=r.loc_name,typ=r.typ_id.loc_name,enabled=not bool(r.outserv),cubicle=cl.GetFullName(),
            breaker=cb.loc_name,open_s=bb['Output Logic'].Tbrkopen,ct=cl.GetContents('*.StaCt',0)[0].cratio,
            vt=cl.GetContents('*.StaVt',0)[0].cratio if uv else None,primary_A=ioc.Ipsetr*r.cctprim/r.cctsec,
            secondary_A=ioc.Ipsetr,pickup_s=ioc.typ_id.Ts,delay_s=bb['tI>'].Tdelay if 'tI>' in bb else ioc.Tset,
            uv_phase_sec_V=uv.Usetr if uv else None,uv_line_pu=uv.Usetr*math.sqrt(3)/100 if uv else None,
            uv_reset_pct=uv.typ_id.Kr if uv else None,uv_pickup_s=uv.typ_id.Ts if uv else None,
            direction=ioc.idir,mta_deg=bb['VI angle directional'].mtau if tag=='BC10' else None,
            ct_orientation=cl.GetContents('*.StaCt',0)[0].iorient)
    try:
        ns.execute(app,pf,'ComLdf',app.GetFromStudyCase('ComLdf').Execute,cmds)
        log['controller']=e.param(devs,mode)
        inc=app.GetFromStudyCase('ComInc'); sim=app.GetFromStudyCase('ComSim')
        inc.iopt_sim='rms';inc.iopt_net='sym';inc.tstart=0;inc.iopt_adapt=0;inc.dtgrd=step;inc.p_event=ev
        for k in ('itrlx','itrmx','itrmxint'):inc.SetAttribute(k,max(inc.GetAttribute(k),40))
        ch=e.channels(st,False)
        ch+=[(br['BC10'],'m:P:bus1','BC10_P_MW'),(br['BC10'],'m:Q:bus1','BC10_Q_Mvar')]
        for tag,(r,ioc,bb) in rels.items():
            obs=[('cb',br[tag],'m:closed'),('relay',r,'s:yout'),('ioc',ioc,'s:yout s:y_s'),('trip',bb['Output Logic'],'s:yout s:y_s'),('meas',bb['Measurement'],'s:Imax')]
            if 'U< (I>)' in bb:obs+=[('uv',bb['U< (I>)'],'s:yout s:Uabs'),('seq',bb['Measurement Seq'],'s:U1')]
            if 'tI>' in bb:obs+=[('timer',bb['tI>'],'s:yout')]
            if tag=='BC10':obs+=[('dir',bb['VI angle directional'],'s:fwd_A s:rev_A')]
            for kind,ob,vsig in obs:
                if tag==block and kind!='cb':continue
                for sig in vsig.split():
                    ch.append((ob,sig,tag+'_'+kind+'_'+sig.replace(':','')))
        sheet=ns.monitor(app,inc,'Trace_'+name,ch)
        log['channels']={key:dict(variable=v,object=o.GetFullName()) for o,v,key in ch}
        sim.tstop=stop
        # Save the input study before ComInc. ComSim can persist a relay-generated
        # EvtSwitch on completion, which must never be part of the delivered inputs.
        if projects is not None:
            assert not p.GetContents('*.EvtSwitch',1)
            projects.append(pkg.duplicate(app,p,name))
        assert not ev.GetContents('*.EvtSwitch',1)
        ns.execute(app,pf,'ComInc',inc.Execute,cmds)
        ns.execute(app,pf,'ComSim',sim.Execute,cmds)
        log['generated_switches']=[dict(time=o.time,target=o.p_target.loc_name if o.p_target else None) for o in ev.GetContents('*.EvtSwitch',1)]
        log['final_closed']={tag:cb.isclosed for tag,cb in br.items()}
        log['native_sim_output']=list(app.GetOutputWindow().GetContent() or [])[:100]
        good=ch
        vec=app.GetActiveStudyCase().CreateObject('IntVec','TraceVec')
        wave=ns.read_wave(sheet,good,vec);vec.Delete()
        write_trace(folder/(name+'.csv'),wave)
        log['numerical_warnings']=sum('不收敛' in msg or 'not converg' in msg.lower() for c in cmds for msg in c['warnings'])
        log['peak_bus_pu']=max(row[k+'_voltage_pu'] for row in wave for k in ('L1','L2','F1','F2','X1','X2'))
        log['end_s']=wave[-1]['time_s']
        log['trip_times']={tag:pkg.first(wave,lambda row:row[tag+'_relay_syout']>.5) for tag in rels if tag!=block}
        log['open_times']={tag:pkg.first(wave,lambda row:row[tag+'_cb_mclosed']<.5) for tag in rels}
        print(name,log['open_times'],'num warnings',log['numerical_warnings'],'max U',round(log['peak_bus_pu'],5),flush=True)
        if not variant:
            assert log['numerical_warnings']==0 and log['peak_bus_pu']<1.3 and abs(log['end_s']-stop)<1e-7
            assert [t for t,x in log['open_times'].items() if x is not None]==([pkg.CASES[name]] if loc else [])
        return wave
    finally:
        ns.write_json(folder/(name+'.json'),log)
RUNS=[('X1',''),('X1','FX1'),('F2',''),('F2','LF2'),('','')]
def extras(app,pf,st,rels):
    for variant,step in [('fine',.0005),('fault_only',.001)]:
        for loc,block in RUNS[:4]:
            test(app,pf,st,rels,loc,block,step=step,variant=variant)
    app.ResetCalculation()
    for tag in ('LF1','LF2','BC10'):rels[tag][1].Ipsetr=.2
    test(app,pf,st,rels,'','',variant='voltage_block')
    app.ResetCalculation()
    for tag in ('LF1','LF2','BC10'):rels[tag][1].Ipsetr=.82 if tag=='BC10' else .74
    ct,=st[-1]['BC10'].bus1.GetContents('*.StaCt',0)
    ct.iorient=1
    test(app,pf,st,rels,'F2','LF2',variant='reverse_ct')
    app.ResetCalculation()
    ct.iorient=0
if __name__=='__main__':
    with begin() as (app,pf,db):
        st,rec=fresh(app,pf)
        rels=build(app,st)
        ns.write_json(HOME/'model.json',rec)
        projects=[]
        for loc,block in RUNS:
            test(app,pf,st,rels,loc,block,projects=projects)
        results=compare.compare()
        assert all(row['sequence_ok'] for row in results.values())
        ns.write_json(HOME/'comparison.json',results)
        (HOME/'comparison.md').write_text(compare.report(results),encoding='utf-8')
        pkg.export(app,projects)
        assert st[0].Activate()==0
        extras(app,pf,st,rels)
        app.ResetCalculation()
        st[0].Deactivate()
        print('Package saved. Run package_s7.py in a separate process to verify in a fresh library.')
