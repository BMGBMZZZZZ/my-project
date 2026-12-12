"""T4 M19 positive-sequence AC calculation at the archived capacitor states. No PF calls."""
from pathlib import Path
import sys,math,csv,json,collections
import numpy as np
here=Path(__file__).resolve().parent
sys.path.insert(0,str(here.parent.parent/'tr4_closeout_20261212'))
from audit_core import D, W, ROOT, HAND, Y, data, rows, num, sha
sys.path.insert(0,str(W))
import step5_native as s

def arr(r,k):
    return np.array([float(x[k]) for x in r])
def tz(k):
    d=tra['TR_'+k]
    r=num(d,'ukr_percent')
    return complex(r,math.sqrt(num(d,'uk_percent')**2-r*r))/100/num(d,'sn_mva')
def lz(k):
    d=line['LINE_'+k];l=num(d,'length_km')
    return complex(num(d,'r_ohm_per_km'),num(d,'x_ohm_per_km'))*l/1225,1j*num(d,'b1_us_per_km')*1e-6*1225*l/2
tra={x['tr_id']:x for x in rows(HAND/'build/transformer.csv')}
line={x['line_id']:x for x in rows(HAND/'build/line.csv')}
zm=tz('MAIN_I');zb=tz('BESS_A');zp=tz('PV_A')
zl,yl=lz('STATION_I');zbl,yb=lz('BESS_A');zpl,yp=lz('PV_A')
load={x['load_id']:num(x,'q_rated_mvar')/num(x,'p_rated_mw')for x in rows(HAND/'build/load.csv')}
load.update({x['motor_id']:math.tan(math.acos(num(x,'cos_phi'))) for x in rows(HAND/'build/motor.csv')})
assert all(num(x,'q_rated_mvar')==5 for x in rows(HAND/'build/shunt.csv'))
assert all(tz('BESS_'+g)==zb and tz('PV_'+g)==zp and lz('PV_'+g)==(zpl,yp) and lz('BESS_'+g)==(zbl,yb) for g in 'ABCD')
assert tz('MAIN_II')==zm and lz('STATION_II')==(zl,yl)
def load_side(sl,cap):
    def solve(t):
        v=1.+0j
        for _ in range(16):
            i=((sl-5j*cap*abs(v)**2)/v).conjugate()
            w=1/t-zm*i
            if np.max(abs(w-v))<1e-12: break
            v=w
        assert np.max(abs(w-v))<1e-10
        return abs(w),sl-5j*cap*abs(w)**2+zm*abs(i)**2
    u,lv=solve(1.)
    # High-side OLTC, neutral initial setting. No tap report is inferred from the PF input field.
    t=np.where(u<.9875,.975,np.where(u>1.0125,1.025,1.))
    revised,lr=solve(t)
    keep=abs(revised-1.)>.0125
    return np.where(keep,u,revised),np.where(keep,lv,lr)
def source_side(pv,b,q,cap):
    vs=vb=vp=hb=hp=np.ones_like(b,dtype=complex)
    for _ in range(25):
        ib=((b+1j*q)/4/vb).conjugate();ip=(pv/4/vp).conjugate()
        lb=ib-hb*yb;lp=ip-hp*yp
        ist=4*(lb+lp-(yb+yp)*vs)-(2*yl+5j*cap)*vs
        vn=1+zl*ist/2
        hbn=vn+zbl*lb;hpn=vn+zpl*lp
        vbn=hbn+zb*ib;vpn=hpn+zp*ip
        err=max(np.max(abs(vn-vs)),np.max(abs(vbn-vb)),np.max(abs(vpn-vp)))
        vs,vb,vp,hb,hp=vn,vbn,vpn,hbn,hpn
        if err<1e-12:break
    assert err<1.e-10
    return (ist-2*yl).conjugate(),abs(vs)
def grid_solve(d,pv,b,cap):
    q=np.zeros_like(b)
    for _ in range(21):
        net,vs=source_side(pv,b,q,cap)
        pcc=d-net
        ex=pcc.imag-abs(pcc.real)*s.TAN
        qt=np.clip(q+ex,0,np.sqrt(np.maximum(0,100.8**2-b**2)))
        qt=np.where(pcc.imag<0,np.minimum(qt,np.maximum(0,q+pcc.imag-1.e-6)),qt)
        mask=(abs(qt-q)>1e-9)&((abs(ex)>1e-6)|(pcc.imag<0))
        if not np.any(mask):break
        q=np.where(mask,qt,q)
    assert not np.any(mask)
    return pcc,q,vs
def run():
    profiles,_=s.profiles()
    plans=data(D/'soc_check_plan.csv')
    acrows=[];summary={'method':'M19 balanced positive-sequence AC calculation. Fixed archived capacitor positions. No PF session.','normal_runs':35040,'historical_points':17520,'native_runs':0,'years':{}}
    for y in Y:
        p=profiles[y]
        plan=[x for x in plans if x['year']==y]
        refpath=ROOT/next(r['依据'] for r in rows(D/'05_时序全工况.csv') if r['口径']=='正常并网' and r['序列']==y)
        ref=data(refpath)
        assert len(p)==len(plan)==len(ref)==8760
        assert all(int(r['hour'])==j for a in (plan,p,ref) for j,r in enumerate(a))
        pf=arr(ref,'pcc_p_mw')+1j*arr(ref,'pcc_q_mvar')
        pv=arr(p,'PV_A_p_mw')*4
        cap={c:arr(ref,c+('_on' if y=='Y0010' else '')) for c in s.CAPS}
        nc=cap['CAP_NEW_I']+cap['CAP_NEW_II']
        demand=0.;vm={}
        for k in ('I','II'):
            sl=-sum(arr(p,n+'_p_mw')*complex(1,load[n]) for n in ('LOAD_'+k+'_IMPORTANT','LOAD_'+k+'_GENERAL','MOTOR_'+k))
            vm[k],r=load_side(sl,cap['CAP_LOAD_'+k])
            demand=demand+r
        assert max(abs(arr(plan,'bess_mw')-4*arr(p,'BESS_A_p_mw')))<1e-6
        rec=summary['years'][y]={'source':refpath.relative_to(ROOT).as_posix(),'source_sha256':sha(refpath)}
        assert np.max(abs(pv-arr(plan,'pv_mw')))<1.e-6
        assert all(abs(float(r['wt_mw']))<1.e-9 and abs(float(r['dg_mw']))<1.e-9 for r in plan)
        assert np.max(abs(demand.real-(-arr(plan,'load_imp_mw')-arr(plan,'load_non_mw'))))<.1
        assert all((cap[c]==0).sum()+(cap[c]==1).sum()==8760 for c in s.CAPS)
        assert np.all(np.isfinite(pf))
        def describe(x):
            return dict(points=len(x),peak_mw=float(x.real.max()),peak_hours=[int(h) for h in np.flatnonzero(x.real>=x.real.max()-1e-7)],
                        minimum_margin_kw=float((22.5-x.real.max())*1000),above_22p5_mw=int((x.real>22.500001).sum()),
                        p_reverse=int((x.real<-.001).sum()),q_reverse=int((x.imag<0).sum()),
                        q_absorption_above_rule=int((x.imag>abs(x.real)*s.TAN+.01).sum()))
        rec['historical_pf']=describe(pf)
        bases={}
        for mode in ('base','A','B'):
            b=arr(plan,'bess_mw' if mode=='base' else mode+'_bess_mw')
            calc,q,vs=grid_solve(demand,pv,b,nc)
            bases[mode]=(calc,q,vs,b)
            assert np.all(np.isfinite(calc))
            rec[mode]=describe(calc)
            if mode=='base':
                p_err=abs((calc-pf).real);q_err=abs((calc-pf).imag)
                rec['base_comparison']=dict(max_p_mw=float(p_err.max()),max_p_hour=int(p_err.argmax()),
                    max_q_mvar=float(q_err.max()),max_q_hour=int(q_err.argmax()),
                    rmse_p_mw=float(np.mean(p_err**2)**.5),max_p_on_original_excess_mw=float(p_err[pf.real>22.500001].max()))
                assert p_err.max()<.00005 and q_err.max()<.0004
                assert np.array_equal(pf.real>22.500001,calc.real>22.500001)
                if y=='Y0010':
                    rec['base_comparison'].update(max_abs_bus10_pu=float(max(max(abs(vm[k]-arr(ref,'BUS_LOAD_10_'+k+'_pu'))) for k in ('I','II'))),
                       max_abs_bus35_new_pu=float(max(abs(vs-arr(ref,'BUS_NEW_35_I_pu')))),max_abs_bess_q_mvar=float(max(abs(q-arr(ref,'bess_total_q_mvar')))))
                    assert rec['base_comparison']['max_abs_bus10_pu']<2.e-6
            else:
                rec[mode]['changed']=int(np.sum(abs(b-bases['base'][3])>1.e-7))
                rec[mode]['max_difference_vs_frozen_loss_mw']=float(max(abs(calc.real-arr(plan,mode+'_pcc_frozen_loss_mw'))))
        live=(abs(bases['A'][3]-bases['base'][3])>1.e-7)|(abs(bases['B'][3]-bases['base'][3])>1.e-7)
        assert all(live[pf.real>22.500001])
        for h in np.flatnonzero(live):
            a=dict(year=y,hour=int(h),timestamp=p[h]['timestamp'],pf_mw=pf[h].real,pf_mvar=pf[h].imag,
                   pf_over_22p5=bool(pf[h].real>22.500001),delta_p_base_mw=float(bases['base'][0][h].real-pf[h].real),
                   u10_I_pu=vm['I'][h],u10_II_pu=vm['II'][h],**{c:int(cap[c][h]) for c in s.CAPS})
            for mode,(calc,q,vs,b) in bases.items():
                a.update({mode+'_'+k:v2 for k,v2 in dict(bess_mw=b[h],bess_mvar=q[h],pcc_mw=calc[h].real,
                         pcc_mvar=calc[h].imag,margin_kw=1000*(22.5-calc[h].real),new35_pu=vs[h]).items()})
            acrows.append({k:round(float(x),10) if isinstance(x,(float,np.floating)) else x for k,x in a.items()})
        print(y,rec['base_comparison'],rec['A'],rec['B'])
    assert len(acrows)==65 and sum(a['pf_over_22p5'] for a in acrows)==30
    summary['inputs']={p.relative_to(ROOT).as_posix():sha(p) for p in [D/'soc_check_plan.csv',*(HAND/'build'/f'{c}.csv' for c in ['transformer','line','load','motor','shunt']),W/'step5_native.py',*s.FILES]}
    with (here/'normal_ac_changed.csv').open('w',encoding='utf-8-sig',newline='')as f:
        w=csv.DictWriter(f,fieldnames=list(acrows[0]))
        w.writeheader();w.writerows(acrows)
    (here/'normal_ac_summary.json').write_text(json.dumps(summary,indent=2,ensure_ascii=False,allow_nan=False),encoding='utf-8')
if __name__=='__main__':
    if not __debug__:raise RuntimeError('Run without -O')
    run()
