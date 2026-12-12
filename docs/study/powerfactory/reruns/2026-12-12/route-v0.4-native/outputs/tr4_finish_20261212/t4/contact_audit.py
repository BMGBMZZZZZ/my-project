"""Cross-reference T4 switching logs and both contact-time sensitivity runs, using frozen exports."""
from pathlib import Path
import sys, csv, json, collections
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parents[1]/'tr4_closeout_20261212'))
from audit_core import D,K,S,R,ROOT,js,data,rows,sha
if not __debug__: raise RuntimeError("Use python -B")
def write(name, group):
    with (HERE/name).open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,list(group[0]))
        writer.writeheader()
        writer.writerows(group)
def ident(r):
    return (r['mode'],r['section'],float(r.get('pcs_limit',r.get('pcs_limit_pu')) or 0),int(r['bess_count']),
            r.get('fault_location',r.get('location')),r['fault'],r['scenario'])
def event(m):
    return 'OUT_TR_MAIN_I' if m in ('M22','M23') else 'NONE'
def close(a,b): return abs(float(a)-float(b))<1e-6
earth=R/'t4_earth'
ft=['3PH','LL','LG','LLG']
device={'50_LOAD_I_IMPORTANT':'LOAD_I_IMPORTANT','50_LOAD_I_GENERAL':'LOAD_I_GENERAL',
        '87L_new':'87_new','87L_load':'87_load','67_new':'67_new','67_load':'67_load'}
target={'0.05':'ST35_P05','0.50':'ST35_P50','0.95':'ST35_P95','LOAD35':'BUS_LOAD_35_I','NEW35':'BUS_NEW_35_I',
        'LOAD_I_IMPORTANT':'END_LOAD_I_IMPORTANT','LOAD_I_GENERAL':'END_LOAD_I_GENERAL'}
origin=[K/'t4_trace_commands.json',earth/'corrected_ground_trace_log.json']
duties=[S/'duty_comshc_log.json',earth/'revised_branch_duty_log.json']
paths=origin+duties+[K/'scan.py']+[D/f for f in ('04_首选与PF映射.csv','05_全矩阵比对.csv','06_开断量修订合并.csv','06_开断追踪有效版本.csv','08_动作与开断反查.csv')]
assert 'event="OUT_TR_MAIN_I" if mode in ("M22","M23") else "NONE"' in (K/'scan.py').read_text('utf8')
traces={}; blocked=0
for fi,f in enumerate(origin):
    for pos,r in enumerate(js(f),1):
        if fi==0 and r['fault']=='LG':continue
        t=r['trace']
        assert int(t['event_settings']['i_shc'][0])==t['initial_event']==ft.index(r['fault'])
        assert r['prefault_solved'] and t['code']==0 and all(s['rc']==0 for s in t['steps'])
        assert not float(t['event_settings']['R_f'][0]) and not float(t['event_settings']['time'][0])
        outputs=[t['begin']]+[s['output']for s in t['steps']]
        assert all(not x['errors'] for x in outputs)
        warnings=[w for x in outputs for w in x['warnings']]
        assert all('未收敛'in w for w in warnings)
        contacts={}
        for step in t['steps']:
            for n,q in step['relay'].items():
                if q['tripped']:
                    [(cb,sec)]=q['switches'].items()
                    if sec>9999:
                        assert r['scenario']=='fail_'+cb
                        blocked+=1
                        continue
                    if not close(sec,step['at_s']):
                        assert device[n] in contacts and close(contacts[device[n]][1],sec)
                        continue
                    assert device[n] not in contacts and close(sec-q['device_time_s'],.06)
                    contacts[device[n]]=(cb,sec,q['device_time_s'])
        assert ident(r) not in traces
        traces[ident(r)]=(contacts,len(warnings),f.name,pos)
assert len(traces)==206 and sum(len(v[0]) for v in traces.values())==180
trace_rows=data(D/'06_开断追踪有效版本.csv')
assert len(trace_rows)==1236 and len({(ident(r),r['relay'])for r in trace_rows})==1236
for r in trace_rows:
    contacts,n,_,_=traces[ident(r)]
    assert int(r['warnings'])==n and (r['relay'] in contacts)==bool(r['trace_switch_confirmed_s'])
    if r['relay'] in contacts:assert close(contacts[r['relay']][1],r['trace_switch_confirmed_s'])
runs={}
for fi,f in enumerate(duties):
    for pos,r in enumerate(js(f),1):
        if 'contact_time_s' not in r or (fi==0 and r['fault']=='LG'):continue
        k=ident(r)
        s=r['settings']
        assert r['event']==event(k[0]) and not r['code'] and not r['errors'] and r['valid']
        assert s['iopt_mde']==3 and s['point'].endswith('\\'+target[k[4]]+'.ElmTerm')
        assert close(s['Ta'],r['contact_time_s']) and close(s['Tk'],r['breaker_trace_interrupt_s'])
        tags=(k,r['relay'],round((s['Tk']-s['Ta'])*1000))
        assert tags not in runs
        runs[tags]=r,f.name,pos
assert len(runs)==360
merged=data(D/'06_开断量修订合并.csv')
matrix={('T4-'+m,z,event(m)) for m,z,*_ in traces}
scenario=data(D/'04_首选与PF映射.csv')
network=data(D/'05_全矩阵比对.csv')
mirrors=[]
for i,x in enumerate(scenario,2):
    if int(x['protection_same_mode_section'])==0:continue
    k=x['chosen_mode'],x['section'],x['event']
    a=network[int(x['native_file_line'])-2]
    assert (a['方式'],a['断面'],a['事故'])==k
    mirrors.append(dict(原映射行=i,外网条件=x['availability'],方式=k[0],断面=k[1],潮流事故=k[2],追踪前置事故=event(k[0][3:]),三字段一致=int(k in matrix),最大支路=a['最大支路'],负载率_pct=a['负载率_pct'],超铭牌=a['超过额定']))
assert len(mirrors)==44 and sum(r['三字段一致']for r in mirrors)==7 and len(matrix)==5
actions=[]; used=[]; by_case=collections.defaultdict(list)
for idx,x in enumerate(rows(D/'08_动作与开断反查.csv'),2):
    k=ident(x); relay=x['relay']
    contact_map,tw,src,trace_id=traces[k]
    cb,tm,tr=contact_map[relay]
    assert cb==x['断路器'] and close(tm,x['trace_switch_confirmed_s'])
    if x['native_relay_s']:assert close(tr,x['native_relay_s'])
    prior=';'.join(c[0]for c in contact_map.values()if c[1]<tm-1.e-6)
    lineids=list(map(int,x['开断量合并表行号'].split()))
    used.extend(lineids)
    seen=set(); warning_rows=0; it=bool(tw); tb=False; sources={}
    for n in lineids:
        r=merged[n-2]
        assert ident(r)==k and r['relay']==relay and r['breaker']==cb and r['event']==event(k[0])
        lag=round(1000*(tm-float(r['contact_time_s'])))
        l,loc,num=runs[k,relay,lag]
        assert l['breaker']==cb and close(l['contact_time_s'],r['contact_time_s'])
        assert prior==r['earlier_open_breakers']==l['earlier_open_breakers']
        assert int(r['original_trace_warnings'])==tw==int(l['original_trace_warnings'])
        ww=l['warnings']; assert len(ww)==int(r['pf_warning_count'])
        sources[lag]=num
        it=it or any('未收敛'in w for w in ww)
        tb=tb or any('250ms'in w for w in ww)
        warning_rows+=int(bool(ww or tw)); seen.add((lag,r['phase']))
    assert seen=={(a,p)for a in [0,20]for p in 'ABC'} and warning_rows==int(x['带告警行数'])
    label='含迭代未收敛' if it else '仅有250ms假设提示' if tb else '整组无告警'
    item=dict(动作表行=idx,方式=k[0],断面=k[1],前置事故=event(k[0]),限流=k[2] or '',储能台数=k[3],故障点=k[4],类型=k[5],条件=k[6],
              装置=relay,断路器=cb,先分设备=prior,出口时标_ms=round(tr*1000,3),分位时标_ms=round(tm*1000,3),
              时标取自='起始追踪' if x['native_relay_s'] else '先分后追踪步骤',有告警行数=warning_rows,含250ms提示=int(tb),含不收敛=int(it),分组判断=label,
              追踪文件=src,追踪序号=trace_id,开断日志=loc,分位计算序号=sources[0],提前20ms序号=sources[20],开断合并行=x['开断量合并表行号'])
    actions.append(item);by_case[k].append(item)
assert sorted(used)==list(range(2,1082))
print(collections.Counter((r['分组判断'],r['含250ms提示'],r['有告警行数'])for r in actions))
print('active',len(by_case),sum(not v[1]for v in traces.values()),len(actions))
print('first missing',[(a['出口时标_ms'],a['分位时标_ms'])for a in actions if a['时标取自']!='起始追踪'])

cases=[]
for k,(contacts,tw,src,ts) in traces.items():
    block=by_case.get(k,[])
    verdict='未记录分位' if not contacts else '含迭代未收敛' if any(r['含不收敛']for r in block) else '含250ms计算假设' if any(r['含250ms提示']for r in block) else '全部分位记录无警'
    cases.append(dict(方式=k[0],断面=k[1],前置事故=event(k[0]),限流=k[2] or '',储能台数=k[3],故障点=k[4],类型=k[5],条件=k[6],
                      追踪告警数=tw,分位数=len(contacts),分位及毫秒=' | '.join(f"{cb} {sec*1000:.3f}"for cb,sec,_ in contacts.values()),
                      记录分类=verdict,追踪文件=src,追踪序号=ts))
assert len(actions)==180 and len(cases)==206 and len(by_case)==116 and blocked==5
assert sum(a['含不收敛'] for a in actions)==52 and sum(a['含250ms提示'] for a in actions)==68
assert sum(a['有告警行数'] for a in actions)==468
assert all(a['断路器'].startswith('CB_ST35')for a in actions if a['有告警行数']==0)
write('180次动作与双时刻开断核对.csv',actions)
write('206例故障追踪.csv',cases)
write('44行前置事故比对.csv',mirrors)
stats=dict(同方式断面行数=len(mirrors),同方式断面前置事故行数=7,前置条件去重数=len(matrix),追踪分类=collections.Counter(a['记录分类']for a in cases),
           触点分类=collections.Counter(a['分组判断']for a in actions),有提示且未收敛=sum(a['含250ms提示'] and a['含不收敛']for a in actions),
           无告警触点位置=collections.Counter(a['断路器']for a in actions if not a['有告警行数']),屏蔽哨兵值=blocked,
           未收敛涉及方式=collections.Counter(a['方式']for a in actions if a['含不收敛']),
           原表出口时标缺失数=sum(a['时标取自']!='起始追踪'for a in actions),原生新增次数=0,来源={p.relative_to(ROOT).as_posix():sha(p)for p in paths})
(HERE/'contact_summary.json').write_text(json.dumps(stats,ensure_ascii=False,indent=2),encoding='utf8')
print(stats['追踪分类'])
