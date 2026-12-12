"""T4 positive-sequence rerun, ComStatsim historical reference only. python -B acn1.py"""
import sys,csv,math
from pathlib import Path
from collections import defaultdict
import numpy as np
HERE=Path(__file__).resolve().parent
OUT=HERE.parents[1]
ROOT=OUT.parent
REC=OUT/'tr4_pf_recovery_20261212'
sys.path.insert(0,str(REC/'ac'))
import normal_ac as ac
from normal_ac import data,rows,sha,zm,zl,yl,zb,yb,zp,yp,zbl,zpl
def save(f,x):
    with (HERE/f).open('w',encoding='utf-8-sig',newline='') as s:
        w=csv.DictWriter(s,fieldnames=list(x[0]))
        w.writeheader()
        w.writerows(x)
def solve_load(sl,ntr,remote,tap):
    v=np.ones_like(sl,dtype=complex)
    for _ in range(35):
        i=np.conj(sl/v)
        hi=i/tap
        st=hi+yl*(v*tap+zm*i*tap)
        vh=1-zl*st if remote else np.ones_like(v)
        vn=vh/tap-zm*i
        err=max(abs(vn-v))
        v=vn
        if err<1e-13:break
    assert err<1e-10
    dem=sl+zm*abs(i)**2
    if remote:dem=(st+yl).conjugate()
    return abs(v),abs(vh),dem*ntr
def solve_source(b,pv,q,n,links,stub):
    vs=vb=vp=hb=hp=np.ones_like(b,dtype=complex)
    for _ in range(35):
        ib=((b+1j*q)/n/vb).conjugate()
        ip=(pv/n/vp).conjugate()
        lb=ib-hb*yb
        lp=ip-hp*yp
        ist=n*(lb+lp-(yb+yp)*vs)-(links*yl+stub)*vs
        vn=1+zl*ist/links if links else np.ones_like(vs)
        hbn=vn+zbl*lb
        hpn=vn+zpl*lp
        vbn=hbn+zb*ib
        vpn=hpn+zp*ip
        err=max(max(abs(vn-vs)),max(abs(vbn-vb)),max(abs(vpn-vp)))
        vs,vb,vp,hb,hp=vn,vbn,vpn,hbn,hpn
        if err<1e-13:break
    assert err<1e-10
    return (ist-links*yl).conjugate(),abs(vs)
def calc(d,pv,b,n,links,stub):
    q=np.zeros_like(b)
    for _ in range(30):
        s,u=solve_source(b,pv,q,n,links,stub)
        p=d-s
        delta=p.imag-p.real*ac.s.TAN
        qnext=q+delta
        if max(abs(delta))<1e-10:break
        q=qnext
    assert max(abs(delta))<1e-8
    return p,q,u
def run():
    old=REC/'screen/PCC_原超限316点.csv'
    trial=HERE.parent/'05_试算逐时调度.csv'
    targets=[r for r in rows(old) if r['B_超限']=='1']
    plan={(r['year'],int(r['hour'])):float(r['bess_MW']) for r in rows(trial)}
    base={(r['year'],int(r['hour'])):float(r['B_bess_mw']) for r in rows(OUT/'tr4_closeout_20261212/soc_check_plan.csv')}
    profiles,_=ac.s.profiles()
    events=defaultdict(list)
    inputs={old,trial,OUT/'tr4_closeout_20261212/soc_check_plan.csv',REC/'ac/normal_ac.py',ac.W/'step5_native.py',*ac.s.FILES}
    inputs.update(ac.HAND/'build'/f'{kind}.csv' for kind in ('load','line','transformer','motor','shunt'))
    sys.path.insert(0,str(HERE.parent))
    from pcc_shift import shift,simulate_normal
    inputs.update([HERE.parent/'pcc_shift.py',OUT/'tr4_closeout_20261212/05_时序全工况.csv',REC/'screen/PCC_两年度22组汇总.csv'])
    topology={(r['年度'],r['事件']):r for r in rows(REC/'screen/PCC_两年度22组汇总.csv')}
    over={(r['年度'],r['事件'],int(r['小时'])) for r in targets}
    alternate={}
    schedule=[]
    annual={}
    diagnostics=[]
    for y in ('Y0001','Y0010'):
        status=[r for r in rows(OUT/'tr4_closeout_20261212/05_时序全工况.csv') if r['序列']==y]
        refplan=[r for r in rows(OUT/'tr4_closeout_20261212/soc_check_plan.csv') if r['year']==y]
        b=ac.arr(refplan,'B_bess_mw')
        oldb=ac.arr(refplan,'bess_mw')
        g=ac.arr(refplan,'B_grid_mw')
        factors=np.array([float(topology[y,r['事件']]['指令生效比例']) for r in status])[:,None]
        pcc=np.zeros((len(status),8760))
        sources={}
        for j,item in enumerate(status):
            h=0
            for src in item['依据'].split(' | '):
                inputs.add(ROOT/src)
                start=h
                for i,r in enumerate(rows(ROOT/src),2):
                    assert int(r['hour'])==h
                    pcc[j,h]=float(r['pcc_p_mw'])
                    h+=1
                sources.setdefault(item['事件'],[]).append((start,h,src))
            assert h==8760
        for j,item in enumerate(status):
            if item['事件']!='NONE':
                annual[y,item['事件']]=pcc[j,:].copy()
        pcc-=factors*(b-oldb)
        d50,_=shift(b,g,pcc,factors,22.450)
        d52,links52=shift(b,g,pcc,factors,22.448)
        assert max(abs(np.array([plan[y,h] for h in range(8760)])-b-d50))<1e-7
        assert max((pcc-factors*d52).flat)<=22.4480001
        end=.50-np.cumsum(np.where(b+d52>0,(b+d52)/.938,(b+d52)*.938))/400.
        assert min(end)>=.299999 and max(end)<=.950001 and min(g-d52)>=-1e-8 and abs(end[-1]-float(refplan[-1]['B_soc_end']))<1e-6
        assert np.array_equal(abs(d50)>1e-8,abs(d52)>1e-8)
        assert abs(sum(d52))<1e-7
        norm,qnorm,unorm=simulate_normal(profiles[y],y,b+d52)
        assert max(norm.real)<=22.500001 and min(norm.real)>-.001 and max(abs(qnorm))<=20.16001
        diagnostics.append(dict(year=y,B_changes=int(sum(abs(b-oldb)>1e-8)),B50_changes=int(sum(abs(d50)>1e-8)),B52_changes=int(sum(abs(d52)>1e-8)),union_h=int(sum((abs(d50)>1e-8)|(abs(b-oldb)>1e-8))),B50_shift_mwh=sum(d50[d50>0]),B52_shift_mwh=sum(d52[d52>0]),B52_SOC_min=min(end),B52_SOC_max=max(end),B52_SOC_end=end[-1],B52_normal_AC_max_mw=max(norm.real),B52_normal_AC_min_mw=min(norm.real),B52_max_bess_Q_mvar=max(qnorm),B52_min_bess_Q_mvar=min(qnorm),B52_min_pcc_Q_mvar=min(norm.imag),B52_absorption_excess=int(sum(norm.imag>abs(norm.real)*ac.s.TAN+.01))))
        print(y,'changed50/52',sum(abs(d50)>1e-8),sum(abs(d52)>1e-8),'only52',sum((abs(d50)<1e-8)&(abs(d52)>1e-8)),flush=True)
        for h in range(8760):
            alternate[y,h]=b[h]+d52[h]
            if abs(d50[h])<1e-8 and abs(d52[h])<1e-8 and abs(b[h]-oldb[h])<1e-8:continue
            schedule.append(dict(year=y,hour=h,B_bess_mw=b[h],B50_change_mw=d50[h],B52_change_mw=d52[h],B52_bess_mw=b[h]+d52[h],B52_grid_mw=g[h]-d52[h],B52_soc_start=.50 if not h else end[h-1],B52_soc_end=end[h]))
            for e in sources:
                if e=='NONE':continue
                start,stop,src=next(t for t in sources[e] if t[0]<=h<t[1])
                events[y,e].append({**topology[y,e],'小时':str(h),'原生表':src,'原生表行号':h-start+2})
    save('B52_check.csv',diagnostics)
    save('B52_changes.csv',[z for z in schedule if abs(z['B52_change_mw'])>1e-8])
    detail=[]
    for (y,e),cases in sorted(events.items()):
        files={}
        raw=[]
        selected=[]
        for r in cases:
            h=int(r['小时'])
            src=ROOT/r['原生表']
            inputs.add(src)
            if src not in files:files[src]=data(src)
            a=files[src][int(r['原生表行号'])-2]
            assert (a['series'],a['event'],a['hour'],a['mode'],a['pcc_ids'],a['native_valid'],a['topology_allowed'],a['native_method'])==(y,e,str(h),r['方式'],r['实际并网点'],'1','1','ComStatsim')
            assert (float(a['unsupplied_load_mw'])>0)==e.startswith('BUSFAULT_BUS_LOAD_10_')
            raw.append(a)
            selected.append(profiles[y][h])
        n=2 if e.startswith('BUSFAULT_BUS_NEW_35_') else 4
        remote=e=='BUSFAULT_BUS_LOAD_35_I'
        split=e.startswith('BUSFAULT_BUS_LOAD_10_')
        ntr=2 if n==2 or e.startswith('OUT_LINE_') else 1
        links=0 if remote else (2 if e.startswith('OUT_TR_') or split else 1)
        stub=yl+yl/(1+yl*zl)
        newstub=stub if e.startswith('BUSFAULT_BUS_LOAD_35_') else 0.
        assert all(len(r['在网储能'].split())==len(r['在网光伏'].split())==n and (r['实际并网点']=='GRID_35_NEW')==remote for r in cases)
        arr=ac.arr
        b0=arr(selected,'BESS_A_p_mw')*n
        pv=arr(selected,'PV_A_p_mw')*n
        b1=np.array([base[y,int(a['hour'])]*n/4 for a in raw])
        b2=np.array([plan[y,int(a['hour'])]*n/4 for a in raw])
        pf=arr(raw,'pcc_p_mw')+1j*arr(raw,'pcc_q_mvar')
        b3=np.array([alternate[y,int(a['hour'])]*n/4 for a in raw])
        for j in np.where(abs(pf.imag-pf.real*ac.s.TAN)>=1e-4)[0]:
            print('deviation',y,e,raw[j]['hour'],pf[j],pf[j].imag-pf[j].real*ac.s.TAN)
        lost=set(raw[0]['lost_load_ids'].split())
        assert all(set(r['lost_load_ids'].split())==lost for r in raw)
        demand=-sum(arr(selected,k+'_p_mw')*complex(1.,ac.load[k]) for k in ac.load if k not in lost)/ntr
        u=np.array([float(a['BUS_LOAD_10_I_pu'] or a['BUS_LOAD_10_II_pu']) for a in raw])
        taps=np.array([1+.025*i for i in range(-3,4)])
        tap=taps[np.argmin([abs(solve_load(demand,ntr,remote,t)[0]-u) for t in taps],axis=0)]
        v,vh,d=solve_load(demand,ntr,remote,tap)
        if n==2:d+=stub.conjugate()
        a0,q0,w0=calc(d,pv,b0,n,links,newstub)
        a1,q1,w1=calc(d,pv,b1,n,links,newstub)
        a2,q2,w2=calc(d,pv,b2,n,links,newstub)
        a3,q3,w3=calc(d,pv,b3,n,links,newstub)
        w=np.array([float(a['BUS_NEW_35_I_pu'] or a['BUS_NEW_35_II_pu']) for a in raw])
        sb=arr(raw,'bess_max_s_mva')
        loss=(a2-a0).real+b2-b0
        print(y,e,len(raw),'err_kW',max(abs((a0-pf).real))*1000,'u10',max(abs(v-u)),'bs',max(abs(abs(b0+1j*q0)/n-sb)),'peak',max(a2.real),max(a3.real))
        for i,r in enumerate(raw):
            detail.append(dict(year=y,event=e,mode=r['mode'],pcc=r['pcc_ids'],hour=r['hour'],native_file=cases[i]['原生表'],line=cases[i]['原生表行号'],online_bess=n,online_tr=ntr,connected_links=links+int(remote),inferred_tap=round((tap[i]-1)/.025),original_bess_mw=b0[i],B_bess_mw=b1[i],trial_bess_mw=b2[i],native_mw=pf[i].real,native_mvar=pf[i].imag,baseline_ac_mw=a0[i].real,baseline_p_error_kw=1000*(a0[i]-pf[i]).real,baseline_q_error_kvar=1000*(a0[i]-pf[i]).imag,baseline_u10_error_pu=v[i]-u[i],baseline_new35_error_pu=w0[i]-w[i],baseline_bess_smax_error_mva=abs(b0[i]+1j*q0[i])/n-sb[i],B_frozen_mw=pf[i].real-b1[i]+b0[i],B_ac_mw=a1[i].real,trial_frozen_mw=pf[i].real-b2[i]+b0[i],trial_ac_mw=a2[i].real,trial_ac_mvar=a2[i].imag,trial_bess_mvar=q2[i],trial_new35_pu=w2[i],loss_delta_vs_native_schedule_kw=1000*loss[i],loss_delta_vs_B_kw=1000*((a2[i]-a1[i]).real+b2[i]-b1[i]),margin_kw=(22.5-a2[i].real)*1000,B52_ac_mw=a3[i].real,B52_bess_mw=b3[i],B52_bess_mvar=q3[i],B52_margin_kw=(22.5-a3[i].real)*1000,B52_loss_delta_vs_B_kw=1000*((a3[i]-a1[i]).real+b3[i]-b1[i]),original_B_over=int((y,e,int(r['hour'])) in over),trial_changed=int(abs(b2[i]-b1[i])>1e-8),B52_changed=int(abs(b3[i]-b1[i])>1e-8)))
    assert len(detail)==len(set((r['year'],r['event'],r['hour']) for r in detail))
    out=[r for r in detail if r['original_B_over']]
    assert len(out)==len(over)==226
    assert len(detail)==1090 and all(r['trial_changed']==r['B52_changed'] for r in detail)
    assert max(abs(r['baseline_p_error_kw']) for r in detail)<.006
    assert max(abs(r['baseline_q_error_kvar']) for r in detail)<.11
    assert max(abs(r['baseline_u10_error_pu']) for r in detail)<2e-7
    assert max(abs(r['baseline_bess_smax_error_mva']) for r in detail)<1.5e-5
    assert all((r['B_ac_mw']>22.500001)==bool(r['original_B_over']) for r in detail)
    save('n1_226.csv',out)
    save('n1_union.csv',detail)
    changed=[r for r in detail if r['trial_changed']]
    assert len(changed)==990
    save('n1_990.csv',changed)
    report=[]
    for group,refs in sorted(annual.items()):
        subset=[r for r in detail if (r['year'],r['event'])==group]
        idx=np.array([int(x['hour']) for x in subset])
        for plan_name,col in [('native','native_mw'),('B','B_ac_mw'),('B50','trial_ac_mw'),('B52','B52_ac_mw')]:
            full=refs.copy()
            full[idx]=[x[col] for x in subset]
            report.append(dict(year=group[0],event=group[1],plan=plan_name,points=len(full),replaced=len(idx) if plan_name!='native' else 0,untouched_native=len(full)-len(idx) if plan_name!='native' else len(full),max_mw=max(full),peak_hour=int(np.argmax(full)),min_mw=min(full),exceed_22p5=int(sum(full>22.500001)),exceed_22p45=int(sum(full>22.450001)),exceed_22p448=int(sum(full>22.448001)),reverse=int(sum(full<-.001)),added_reverse_vs_native=int(sum((refs>=-.001)&(full<-.001))),max_unchanged_mw=max(np.delete(refs,idx)),min_margin_kw=(22.5-max(full))*1000))
    save('annual_by_event.csv',report)
    for k in ['native','B','B50','B52']:
        rr=[r for r in report if r['plan']==k]
        print('annual',k,len(detail),max(x['max_mw'] for x in rr),max(x['max_unchanged_mw'] for x in rr),[sum(x[key] for x in rr) for key in ('exceed_22p5','exceed_22p45','exceed_22p448','reverse','added_reverse_vs_native')])
    save('inputs.csv',[dict(path=p.relative_to(ROOT).as_posix(),sha256=sha(p)) for p in sorted(inputs)])
if __name__=='__main__':
    if not __debug__:raise RuntimeError("Run without -O")
    run()
