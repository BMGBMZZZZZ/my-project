"""从归档记录重算研究定值窗口，并以同一故障和电阻成对判定主后备。无需启动 PF。"""
from audit_core import *
import numpy as np
import pandas as pd

J = L/'s7_f2_resistance'
G = R/'s7_relays'
P1 = O/'tr4_s7_f2_closure_20261211'
LIMIT = 1.1*10000/math.sqrt(3)/10.5
out = {}
prefix='s7_protect_'

def static_check():
    src=js(G/'checks.json')['source_files']
    assert all(sha(ROOT/p.replace('\\','/'))==s for p,s in src.items())
    wins=index(rows(G/'device_windows.csv'),'state limit_In voltage_gate relay')
    bd=data(G/'boundaries.csv')
    assert len(wins)==70 and len(bd)==len(index(bd,'state limit_In voltage_gate lower upper downstream_setting_A site fault'))==570
    grouped=C.defaultdict(list)
    for b in bd:
        assert b['status']=='solved' and not num(b,'numerical_grid_gaps') and not num(b,'numerical_boundary_gaps')
        grouped[key(b,'state limit_In voltage_gate lower upper downstream_setting_A')].append(b)
    result=[]
    for x in rows(G/'coordination_summary.csv'):
        seq=grouped.pop(key(x,'state limit_In voltage_gate lower upper lower_A'))
        w=wins[key(x,'state limit_In voltage_gate upper')]
        lower=max(num(w,'lower_A'),max(num(r,'upstream_coord_floor_A') for r in seq))
        upper=min(num(w,'main_ceiling_A'),num(w,'remote_ceiling_A',float('inf')))
        assert len(seq)==int(x['total']) and abs(lower-num(x,'required_A'))<1e-7 and abs(upper-num(x,'allowed_A'))<1e-7
        test={num(r,'upstream_test_setting_A')for r in seq}
        assert len(test)==1
        setting=test.pop()
        ok=lower<=setting<=upper and yes(w,'main_gate_ok') and yes(w,'remote_gate_ok')
        assert ok==yes(x,'test_setting_satisfies_window')
        result.append(dict(方式=x['state'],限流档=x['limit_In'],电压判据=x['voltage_gate'],下级=x['lower'],下级_A=x['lower_A'],上级=x['upper'],上级试值_A=setting,上级下限_A=lower,上级上限_A=upper,上级试值符合窗口=ok,边界数=len(seq),来源控制行=x['critical_source_line']))
    assert not grouped
    tab(prefix+'静态配合.csv',result)
    gates=data(P1/'comparison/voltage_gate_tolerance.csv')
    assert len(gates)==len(index(gates,'fault site policy profile'))
    tab(prefix+'分层欠压.csv',[dict(故障=r['fault'],部位=r['site'],策略=r['policy'],误差组合=r['profile'],主门=r['LF2_gate_pu'],备门=r['BC10_gate_pu'],主边界_ohm=r['LF2_max_rf_ohm'],备边界_ohm=r['BC10_max_rf_ohm'],主备静态重叠上界_ohm=min(num(r,'LF2_max_rf_ohm'),num(r,'BC10_max_rf_ohm')),主退时备许可=r['BC10_gate_open_when_LF2_drops'],许可时备配合下限_A=r['needed_BC10_pickup_when_gated_A'])for r in gates if r['policy'].startswith('Umin')])
    out['static']={'boundaries':len(bd),'window_groups':len(result),'outside':sum(not t['上级试值符合窗口'] for t in result),'gate_comparisons':len(gates)}

def previous():
    records=[]
    for pf in sorted(G.glob('*/reports.json')):
        for x in js(pf)['cases']:
            assert x==js(pf.parent/(x['case']+'.json'))
            assert x['qualified_selective_case']==(x['quality']=='有效' and x['selectivity_ok'])
            records.append(dict(批次=pf.parent.name,编号=x['case'],故障=x['phase'] if x['location'] else '无故障',部位=x['location'],禁用=x['disabled'],分位读回=x['observed_open_s'],动作符合预期=x['selectivity_ok'],迭代告警=x['numerical_warnings'],证据=x['quality'],有效且选择正确=x['qualified_selective_case']))
    assert len(records)==27
    tab(prefix+'原模型27例.csv',records)
    re=js(H/'pfd_reimport.json')
    assert re['sha256']==sha(H/'S7_F2_1p1In_HardCap.pfd') and re['all_four_replayed']
    pure=js(H/'tolerance_fault_only/verification.json')['cases']
    pairs=[]
    for f in [H/'audit',H/'audit/fine_step']:
        samples=C.defaultdict(list)
        for s in rows(f/'fault_phase_samples.csv'):
            samples[s['case'],s['run']].append(max(num(s,'ES2_'+p+'_A')for p in 'ABC'))
        for x in rows(f/'before_after_summary.csv'):
            c=x['case'];y=re['cases'][c];z=pure[c]
            initial=num(x,'first_fault_side_sample_old_peak_A')
            new=max(samples[c,'corrected'])
            if f.name=='audit':
                assert abs(initial-samples[c,'old'][0])<1e-6 and initial>LIMIT
                assert abs(y['abc_peak_A']-new)<1e-6
            assert new<LIMIT and abs(num(x,'whole_fault_max_new_A')-new)<1e-6
            assert z['closed_loop'] and z['phases_capped'] and z['quality']=='有效' and y['opened']==x['only_opened_breaker']
            assert abs(y['open_s']-z['switches'][y['opened']])<1e-6
            assert abs(y['open_s']*1000-num(x,'corrected_open_after_fault_ms'))<.51
            assert not yes(x,'pcs_tripped') and yes(x,'passed') and not num(x,'native_numerical_warnings')
            pairs.append(dict(算例=c,步长_ms=.5 if f.name=='audit' else .25,旧模型原步长首样_A=initial,修正模型首样_A=num(x,'first_fault_side_sample_new_peak_A'),全故障窗峰值_A=new,上限_A=LIMIT,开关=y['opened'],跳令_ms=num(x,'corrected_trip_after_fault_ms'),分位_ms=num(x,'corrected_open_after_fault_ms'),原步长回导分位_ms=y['open_s']*1000,原步长纯故障偏差门分位_ms=z['switches'][y['opened']]*1000))
    assert len(pairs)==8
    tab(prefix+'金属性对照.csv',pairs)
    out['old_model']={'attempts':len(records),'qualified':[r['批次']+'/'+r['编号'] for r in records if r['有效且选择正确']],'new_metallic_rows':len(pairs),'pfd_sha256':re['sha256']}

def first(t,flag):
    return round(float(t[flag][0]),6) if np.any(flag) else None

def measure(r):
    p=J/r['record'].replace('\\','/')
    a=js(p)
    fault,role=r['case'].split('_')
    expected='LF2' if role=='main' else 'BC10'
    timer=400 if role=='main' else 600
    tol=r['batch']=='tolerance'
    assert a['qualified_calc'] and not a['numerical_warnings'] and a['expected']==expected
    assert all(c['rc']==0 and not c['errors'] for c in a['commands'])
    assert a['fault_readback']['target']=='F2' and a['fault_readback']['time_s']==.5
    assert a['fault_readback']['code']==(1 if fault=='LL' else 3)
    assert num(r,'resistance_ohm')==a['Rf_ohm'] and a['Rf_ohm']==a['fault_readback']['R_f']
    assert C.Counter(x['kind'] for x in a['input_events'])=={'EvtShc':1,'EvtLod':2}
    setting=a['settings'][expected]
    assert abs(setting['pickup_A']-(330 if role=='main' else 332))<.001
    assert abs(setting['timer_s']*1000-timer)<.001
    assert abs(setting['minimum_line_voltage_pu']-((.39 if tol else .4) if role=='main' else (.38 if tol else .37)))<1e-6
    df=pd.read_csv(p.parent/a['trace'],compression='gzip',float_precision='round_trip')
    t=(df.time_s.values-.5)*1000
    assert np.all(np.diff(t)>=-1e-6) and abs(t[-1]-1000*(a.get('stop_s',2.4)-.5))<1e-5
    assert (role=='main')==('LF2_trip' in df)
    t0=t>=-1e-6
    opens={k[:-7]:v for k in df if k.endswith('_closed') and (v:=first(t,t0&(df[k].values<.5))) is not None}
    trips={k[:-5]:v for k in df if k.endswith('_trip') and (v:=first(t,t0&(df[k].values>.5))) is not None}
    assert set(opens)==set(a['opens_s'])<=set(trips)==set(a['trips_s'])<={expected}
    op=opens.get(expected);tr=trips.get(expected)
    assert op is None or (abs(op-1000*a['opens_s'][expected])<1e-4 and abs(op-tr-60)<.6)
    assert tr is None or abs(tr-1000*a['trips_s'][expected])<1e-4
    active=t0&(t<=(op+1e-5 if op is not None else t[-1]))
    peak=1000*abs(df[['ES2_I'+p for p in 'ABC']].values[active]).max()
    assert abs(peak-num(r,'ESS2_faulted_peak_A'))<1e-6 and peak<LIMIT
    start=first(t,active&(df[expected+'_oc'].values>.5))
    permit=first(t,active&(df[expected+'_permit'].values>.5))
    assert (start is None)==(not r['first_native_pickup_ms'])
    valid=active&(df[expected+'_oc'].values>.5)&(df[expected+'_permit'].values>.5)
    if role=='backup':valid&=(df[['BC10_fwd_'+p for p in 'ABC']].values>.5).any(axis=1)
    edges=np.diff(np.r_[0,valid.astype(int),0])
    spans=t[np.flatnonzero(edges==-1)-1]-t[np.flatnonzero(edges==1)]
    longest=round(float(max(spans,default=0)),5)
    last=df.iloc[-1]; win=t>=(op+25-1e-5) if op is not None else np.zeros(t.shape,dtype=bool)
    cut=1000*abs(df[[expected+'_I'+p for p in 'ABC']].values[win]).max() if win.any() else None
    recovery=.90<=last.U_L1<=1.10 and last.Motor1_speed>=.90 and last.U_F2<.05 and (last.U_L2>=.9 if role=='main' else last.U_L2<.05)
    passed=op is not None and cut is not None and cut<.01 and recovery
    assert passed==(r['status']=='pass')
    if passed:status='按判据恢复且2秒内分位' if op<=2000 else '超2秒分位后恢复'
    elif op is not None:status='分位后记录不足25毫秒且末态未恢复'
    elif tr is not None:status='已发跳令未见分位'
    elif permit is not None:status='许可后未到定时'
    elif start is None:status='未见过流启动及欠压许可'
    else:status='过流已启动但未见欠压许可'
    return dict(故障=fault,位置=expected,门组合='偏差' if tol else '名义',步长_ms=num(r,'step_ms'),电阻_ohm=a['Rf_ohm'],批次=r['batch'],观察_ms=round(float(t[-1]),5),过流启动_ms=start,首次欠压许可_ms=permit,过流许可及方向最长连续采样_ms=longest,设定延时_ms=timer,跳令_ms=tr,分位_ms=op,分位后余时_ms=round(t[-1]-op,4)if op is not None else None,分位25ms后最大_A=cut,Ⅰ段末压_pu=last.U_L1,Ⅱ段末压_pu=last.U_L2,F2末压_pu=last.U_F2,电机末速_pu=last.Motor1_speed,储能峰值_A=float(peak),状态=status,原判据=r['status'],符合2秒对照=bool(passed and op<=2000),初值Pmax提示=any('Pmax' in ln for c in a['commands']for ln in c['warnings']),依据=r['record'].replace('\\','/'))

def run():
    static_check();previous()
    cases=[measure(r)for r in rows(J/'resistance_sweep.csv')]
    assert len(cases)==78
    tab(prefix+'逐次时序.csv',cases)
    groups=C.defaultdict(dict)
    for r in cases:
        group=groups[key(r,'故障 门组合 步长_ms 观察_ms 电阻_ohm')]
        assert r['位置'] not in group
        group[r['位置']]=r
    pairs=[]
    for k,group in sorted(groups.items()):
        complete=len(group)==2
        both=complete and all(q['符合2秒对照'] for q in group.values())
        a=group.get('LF2',{});b=group.get('BC10',{})
        pairs.append(dict(zip('故障 门组合 步长_ms 观察_ms 电阻_ohm'.split(),k))|dict(主保护状态=a.get('状态','未测'),后备状态=b.get('状态','未测'),主分位_ms=a.get('分位_ms'),后备分位_ms=b.get('分位_ms'),两次试验分位差_ms=round(b['分位_ms']-a['分位_ms'],4)if both else None,同点结论='同点通过' if both else '未同时满足' if complete else '缺另一路同点',主记录=a.get('依据'),后备记录=b.get('依据')))
    tab(prefix+'同点配对.csv',pairs)
    out['sweep']={'runs':len(cases),'classification':C.Counter(x['状态']for x in cases),'pmax_warnings':sum(x['初值Pmax提示']for x in cases),'pairs':C.Counter(x['同点结论']for x in pairs),'samples':{f+gate:[q['电阻_ohm']for q in pairs if q['同点结论']=='同点通过' and q['故障']==f and q['门组合']==gate] for f in ('LL','LLG') for gate in ('名义','偏差')},'peak_record':max(cases,key=lambda x:x['储能峰值_A'])['依据'],'limit_A':LIMIT,'minimum_margin_A':LIMIT-max(x['储能峰值_A']for x in cases)}
    dump(prefix+'result.json',out);print(json.dumps(out,ensure_ascii=False))
if __name__=='__main__':
    run()

