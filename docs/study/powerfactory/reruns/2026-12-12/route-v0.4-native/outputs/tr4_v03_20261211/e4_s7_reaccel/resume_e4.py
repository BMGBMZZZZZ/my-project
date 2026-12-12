from pathlib import Path
import sys,os,tempfile,time,json,math,traceback
HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[2]
ARCH=ROOT/'outputs/tr4_archive/TR4-PF-v0.11-2026-12-11'
R=ARCH/'docs/study/powerfactory/reruns'
FU=R/'2026-12-11/route-v0.11-followup'
D7=R/'2026-12-10/route-v0.11/d7_motor_prep'
sys.path[:0]=[str(FU),str(FU/'s7_reacceleration'),str(R/'2026-12-11/route-v0.11-fault-closure/s7')]
import native_support as ns, drive,run_s7 as fx
PF=Path(os.environ.get('PF_ROOT',r'D:\Program Files\DIgSILENT\PowerFactory 2024'))
sys.stdout.reconfigure(encoding='utf-8',errors='backslashreplace')

from itertools import product
import argparse,csv,cmath,gzip,hashlib,shutil
from collections import Counter,defaultdict
FPF=.92
ETA=.91
MPF=.82
NOM=math.sqrt(3)*10.5*245.7/1000*FPF
OUT=HERE
def setup(app,pf,stock,state,idx,report):
    user=app.GetCurrentUser()
    candidates=sorted(user.GetContents('S7_D7_*.IntPrj',0),key=lambda x:x.loc_name)
    p=candidates[idx]
    assert app.ActivateProject(p.loc_name)==0
    grid,=[x for x in app.GetCalcRelevantObjects('*.ElmNet') if x.GetContents('D7_Motor_1.ElmAsm',0)]
    def byclass(key):return {obj.loc_name:obj for obj in grid.GetContents('*.'+key,0)}
    bus,lines,sources=map(byclass,('ElmTerm','ElmLne','ElmGenstat'))
    xy=byclass('ElmXnet')
    for x in xy.values():x.outserv=1
    for x in sources.values():x.outserv=1
    sides=(1,) if state=='Iopen_ES2' else (1,2)
    bc=byclass('ElmCoup')['BC10']
    bc.on_off=int(2 in sides)
    br={'BC10':bc,'FX1':drive.breaker_for(grid,lines['FX1'],'FX1_cut')}
    motors,loads,vfds={},{},{}
    eq=app.GetProjectFolder('equip')
    typ=eq.CreateObject('TypLod','E4_PQ_07')
    typ.lodst=0
    typ.i_nln=2
    typ.aP=typ.bP=typ.aQ=typ.bQ=0.
    typ.kpu=typ.kqu=0.
    typ.udmin=.70
    typ.udmax=1.6
    assert typ.lodst==0 and typ.loddy==100 and abs(typ.udmin-.70)<1e-5
    report['type']={k:typ.GetAttribute(k) for k in 'lodst loddy udmin udmax i_nln aP aQ bP bQ cP cQ kpu kqu'.split()}
    for i in (1,2):
        m=byclass('ElmAsm')[f'D7_Motor_{i}']
        s=byclass('ElmLod')[f'D7_Static_{i}']
        if i not in sides:
            m.outserv=s.outserv=1
            continue
        s.typ_id=typ
        v=grid.CreateObject('ElmLod',f'E4_VFD_{i}')
        v.bus1=bus[f'F{i}'].CreateObject('StaCubic',f'VFD{i}')
        v.typ_id=typ
        v.iopt_type=1
        v.ramp_type=1
        motors[i],loads[i],vfds[i]=m,s,v
    block=fx.with_continuous_limit(app,True)
    ns.execute(app,pf,'BlkDef.Check',block.Check,report['commands'])
    devs={}
    for name in (('ESS2','ESS1') if state=='I01_2ESS' else ('ESS2',)):
        s=sources['Inverter_'+name]
        ref=name=='ESS2'
        s.outserv,s.ip_ctrl,s.av_mode,s.usetp=0,int(ref),'constv' if ref else 'constq',1.
        devs[name]=ns.turn_on_gfm(app,grid,stock,block,s,name)
    report['project']=p.loc_name
    report['geometry']={k:(l.bus1.GetParent().loc_name,l.bus2.GetParent().loc_name,l.dline) for k,l in lines.items()}
    report['BC10']=bc.on_off
    report['pcs_MVA']={k:z[0].sgn for k,z in devs.items()}
    report['motor_type']={k:motors[1].typ_id.GetAttribute(k) for k in 'cosn effic aiazn coazn i_cage'.split()}
    if state=='START':
        br['start']=drive.customer_switch(grid,motors[1],'Direct_motor')
    return p,bus,lines,motors,loads,vfds,devs,br

def param(devs,mode):
    params={n:ns.parameter_set(device,mode) for n,device in devs.items()}
    out={}
    for n,x in params.items():
        x[6]=.025
        ctl=devs[n][2]
        ctl.params=x
        v=ctl.params
        assert len(v)==len(x) and all(math.isclose(a,b,rel_tol=2e-7,abs_tol=1e-8) for a,b in zip(x,v))
        out[n]=dict(zip(ns.PARAMS.split(','),v))
    return out

def adjust(setup,ax,j,n,lf,vf,start):
    _,bus,lines,ms,ss,vs,devs,br=setup
    br['BC10'].on_off=int(2 in ms)
    br['FX1'].on_off=1
    if start:br['start'].on_off=0
    info={}
    for i,m in ms.items():
        a=0 if start and i==2 else ax
        p=lf*NOM-a/ETA
        if p<=0:raise ValueError('motor exceeds feeder demand')
        m.outserv=int(a==0)
        if a:
            m.typ_id.pgn=a*1000
            m.typ_id.tag=j
            m.pgini=a
            m.mdmex=n
            assert math.isclose(m.typ_id.pgn,a*1000,rel_tol=1e-6)
        for load,ratio in ((ss[i],1-vf),(vs[i],vf)):
            load.plini=p*ratio
            load.qlini=p*ratio*math.tan(math.acos(FPF))
        info[i]=dict(shaft_mw=a,static_mw=ss[i].plini,vfd_mw=vs[i].plini,J_kgm2=m.typ_id.J if a else None)
    for conv,_,_,_ in devs.values():conv.pgini=lf*NOM*len(ms)/len(devs)
    return info

def channels(setup,asym):
    p,b,lines,ms,ss,vs,devs,br=setup
    uv='m:u1' if asym else 'm:u'
    ic='m:I1:bus1' if asym else 'm:I:bus1'
    rows=[]
    for i,m in ms.items():
        for key in (f'L{i}',f'F{i}',f'X{i}'):
            rows.append((b[key],uv,f'{key}_voltage_pu'))
            if asym:
                for ph in 'ABC':
                    rows += [(b[key],'m:u:'+ph,f'{key}_{ph}_u'),(b[key],'m:phiu:'+ph,f'{key}_{ph}_angle')]
        if not m.outserv:rows.append((m,'s:speed',f'motor{i}_speed_pu'))
        rows.append((vs[i],ic,f'vfd{i}_ka'))
    for key,obj in [(f'LF{i}',lines[f'LF{i}']) for i in ms]+[('FX1',lines['FX1'])]+([('BC10',br['BC10'])] if 2 in ms else []):
        rows.append((obj,ic,key+'_current_ka'))
        if asym:rows.extend((obj,'m:I:bus1:'+ph,f'{key}_{ph}_i') for ph in 'ABC')
    for key,(conv,port,ctl,_) in devs.items():
        rows.extend([(port,uv,f'{key}_voltage_pu'),(conv,ic,f'{key}_current_ka'),(ctl,'s:trip',key+'_trip'),(ctl,'s:f_hz',key+'_frequency_hz')])
        if asym:rows.extend((conv,'m:I:bus1:'+ph,f'{key}_{ph}_i') for ph in 'ABC')
    return rows

def convert(rows,setup):
    drive.phase_metrics(rows,setup[3].keys(),setup[6].keys())
    for r in rows:
        for i in setup[3]:
            for key in (f'F{i}',f'X{i}'):
                a,b,c=[cmath.rect(r[f'{key}_{ph}_u'],math.radians(r[f'{key}_{ph}_angle'])) for ph in 'ABC']
                r[key+'_voltage_pu']=min(abs(a-b),abs(b-c),abs(a-c))/math.sqrt(3)
        r['FX1_current_ka']=max(r[f'FX1_{ph}_i'] for ph in 'ABC')

def bounded_rms(app,pf,name,ev,ch,stop,cmds,step,network,log):
    inc,sim=(app.GetFromStudyCase(k) for k in ('ComInc','ComSim'))
    inc.iopt_sim,inc.iopt_net='rms',network
    inc.dtgrd,inc.iopt_adapt,inc.tstart=step,0,0.
    inc.p_event=ev
    sheet=ns.monitor(app,inc,'RMS_E4',ch)
    vec=app.GetActiveStudyCase().CreateObject('IntVec','RMS_vector')
    try:
        ns.execute(app,pf,'ComInc',inc.Execute,cmds)
        off=.5 if name=='START' else .5+drive.EVENTS[name][2]
        ends=sorted({.535,off+.04,off+.22,off+.55,off+1.,off+1.6,off+2.3,off+3.,off+4.,stop})
        for end in ends:
            sim.tstop=end
            ns.execute(app,pf,'ComSim',sim.Execute,cmds)
            cmds[-1]['until_s']=end
            if cmds[-1]['warning_count']>80 and any('不收敛' in t or 'not converg' in t.lower() for t in cmds[-1]['warnings']):
                log['halt']='excessive iteration warnings'
                break
        wave=ns.read_wave(sheet,ch,vec)
        if not log.get('halt') and abs(wave[-1]['time_s']-stop)>step+1e-8:
            raise RuntimeError(f"Only {wave[-1]['time_s']} s reached of {stop} s")
        return wave
    finally:
        if vec:vec.Delete()
        sheet.Delete()

def collect(app,pf,setup,name,mode,dt,stop,log,schedule):
    p,b,l,ms,ss,vs,d,br=setup
    start=name=='START'
    ev=app.GetFromStudyCase('IntEvt')
    ns.reset_events(ev)
    net='sym'
    if start:
        ns.switch(ev,'Direct_start',br['start'],.5,True)
    else:
        target,breaker,duration,code,net,_=drive.EVENTS[name]
        ns.fault(ev,'Fault',b[target],.5,code)
        ns.switch(ev,'Isolate',br[breaker],.5+duration,False)
        ns.fault(ev,'Clear',b[target],.5+duration+.001,4)
    for i,(t,drop,back) in schedule.items():
        if drop<.0001:continue
        event=ev.CreateObject('EvtLod',f'VFD{i}_drop')
        event.time,event.p_target,event.dP,event.dQ=t,vs[i],-100*drop,-100*drop
        if back is not None:
            event=ev.CreateObject('EvtLod',f'VFD{i}_restart')
            event.time,event.p_target,event.dP,event.dQ=back,vs[i],100*drop,100*drop
            event.iopt_type=1
            event.t_ramp=2.
    log['schedule']=schedule
    rec=log['commands']=[]
    ns.execute(app,pf,'ComLdf',app.GetFromStudyCase('ComLdf').Execute,rec)
    assert app.IsLdfValid()
    log['controller']=param(d,mode)
    ch=channels(setup,net=='unsym')
    inc=app.GetFromStudyCase('ComInc')
    for k in ('itrlx','itrmx','itrmxint'):
        inc.SetAttribute(k,max(inc.GetAttribute(k),40))
    rows=bounded_rms(app,pf,name,ev,ch,stop,rec,dt,net,log)
    if net=='unsym':convert(rows,setup)
    log['end_s']=rows[-1]['time_s']
    return rows

def vfd_order(rows,i,dt):
    key=f'F{i}_voltage_pu'
    rem=[r for r in rows if r['time_s']>=.5-1e-8]
    low=next((r for r in rem if r[key]<.7-1e-6),None)
    if low is None:return (.5+dt,0,None)
    stamp=low['time_s']+dt
    min_u=min(r[key] for r in rem if r['time_s']<=stamp+1e-8)
    dep=min(1,max(0,(.7-min_u)/.2))
    begin=None
    for r in rem:
        if r['time_s']<stamp:continue
        if r[key]<=.9:
            begin=None
        elif begin is None:begin=r['time_s']
        elif r['time_s']>=begin+.20-1e-7:return (stamp,dep,r['time_s'])
    return stamp,dep,None

def same(a,b,dt):
    return abs(a[0]-b[0])<dt*1.1 and abs(a[1]-b[1])<.01 and (a[2]==b[2] or a[2]!=None and b[2]!=None and abs(a[2]-b[2])<dt*1.1)
def solve(app,pf,st,name,mode,dt,stop,rec,hard=False):
    schedule={} if name=='START' or hard else {i:(.5+dt,1.,None if name=='LF2_3ph' and i==2 else .5+drive.EVENTS[name][2]+.205) for i in st[3]}
    passes=rec['runs']=[]
    for ix in range(3):
        log={}
        passes.append(log)
        w=collect(app,pf,st,name,mode,dt,stop,log,schedule)
        if log.get('halt'):
            rec['vfd_consistent']=False
            rec['quality_stop']=log['halt']
            return w
        expected={} if hard else {i:vfd_order(w,i,dt) for i in st[3]}
        log['predicted']=expected
        if max(r[f'L{i}_voltage_pu'] for r in w for i in st[3])>1.3:
            rec['vfd_consistent']=False
            rec['quality_stop']='station > 1.3 pu'
            return w
        if all(same(schedule.get(i,(.5+dt,0,None)),v,dt) for i,v in expected.items()):
            rec['vfd_consistent']=True
            return w
        schedule=expected
    rec['vfd_consistent']=False
    return w

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--batch',default='pilot')
    parser.add_argument('--states',nargs='+',default=['START','I01_ES2','Iopen_ES2','I01_2ESS'])
    args=parser.parse_args()
    batch=args.batch
    out=HERE/batch
    out.mkdir(exist_ok=True)
    (out/'traces').mkdir(exist_ok=True)
    with ns.engine(PF,Path(tempfile.gettempdir()),'tr4_e4_run_') as (app,pf,db):
        user=app.GetCurrentUser()
        q=user.CreateObject('ComPfdimport','E4_open')
        q.g_file=str(D7/'S7_motor_cases.pfd')
        q.g_target=user
        q.activatePrj=0
        rc=q.Execute()
        n=len(user.GetContents('S7_D7_*.IntPrj',0))
        print('PF',pf.__version__,db,'import',rc,n,flush=True)
        assert rc==0 and n==12
        meta={'workspace':str(db),'version':pf.__version__,'pfd_rc':rc,'projects':n,'pfd_sha256':hashlib.sha256((D7/'S7_motor_cases.pfd').read_bytes()).hexdigest(),'setups':[]}
        stock=ns.template(app)
        for idx,state in enumerate(args.states):
            base={'state':state,'commands':[]}
            meta['setups'].append(base)
            st=setup(app,pf,stock,state,idx,base)
            ns.write_json(out/'model_segmented.json',meta)
            print(state,base['project'],base['type'],flush=True)
            plan=cases_for(batch,state)
            for cid,mode,name,ax,j,n,lf,vf,hard,dt,stop in plan:
                dest=out/(cid+'.json')
                if dest.exists():continue
                start=time.time()
                rec={'bounded':True,'id':cid,'state':state,'event':name,'mode':mode,'ax':ax,'j':j,'n':n,'lf':lf,'vf':vf,'hard':hard,'dt':dt,'stop':stop}
                try:
                    rec['demand']=adjust(st,ax,j,n,lf,vf,state=='START')
                    w=solve(app,pf,st,name,mode,dt,stop,rec,hard)
                    drive.save_wave(out/'traces'/(cid+'.csv.gz'),w)
                    print(cid,len(w),len(rec['runs']),rec['vfd_consistent'],round(time.time()-start,2),flush=True)
                    if batch=='pilot':
                        for t in (0,.51,.8,1.,1.5,1.9,2.9,4,6):
                            r=min(w,key=lambda q:abs(q['time_s']-t))
                            print(t,[round(r[k],4) for k in ('F1_voltage_pu','vfd1_ka','F2_voltage_pu','vfd2_ka','motor1_speed_pu') if k in r])
                        print(rec['runs'][-1]['commands'][-1]['warnings'][:3],flush=True)
                except Exception as err:
                    rec['error']=str(err)
                    rec['traceback']=traceback.format_exc()
                    print(cid,rec['traceback'][:1100],flush=True)
                ns.write_json(dest,rec)
            st[0].Deactivate()


def cases_for(batch,state):
    if batch=='pilot':
        todo={'I01_ES2':[(0,'FX1_3ph'),(.5,'FX1_2ph'),(1.,'LF2_3ph')],'START':[(.5,'START')],'Iopen_ES2':[(0,'FX1_2ph')],'I01_2ESS':[(.5,'FX1_3ph')]}
        return [(state+name,'B1',name,a,1,2,1 if state=='I01_2ESS' else .6,.5,False,.005,6.) for a,name in todo[state]]
    lf=1. if state=='I01_2ESS' else .6
    plan=[]
    def add(mode,name,a,j,n,lf,vf=.5,hard=False,dt=.005,stop=6.):
        tag=f'{state}_{mode}_{name}_P{int(a*10):02d}_J{j}_N{n}'
        if batch=='sensitivity':tag+=f'_L{int(lf*100)}_V{int(vf*100)}_H{int(hard)}'
        if dt>.005:tag+='_'+str(int(dt*1000))+'ms'
        plan.append((tag,mode,name,a,j,n,lf,vf,hard,dt,stop))
    if state=='START':
        for a,mode in product((.5,1.,1.5),('A1','B1')):add(mode,'START',a,1,2,.6)
    else:
        events=tuple(ev for ev in drive.EVENTS if state!='Iopen_ES2' or ev!='LF2_3ph')
        for a,mode in product((0.,.5,1.,1.5),('A1','B1')):
            if batch=='base':
                for (j,n),name in product(((1,2),) if not a else product((1,3),(2,0)),events):
                    add(mode,name,a,j,n,lf)
            if batch in ('base','review') and a in (0.,1.5):
                for name in events:add(mode,name,a,1,2,lf,dt=.01,stop=8.)
    return plan
if __name__=='__main__':main()

