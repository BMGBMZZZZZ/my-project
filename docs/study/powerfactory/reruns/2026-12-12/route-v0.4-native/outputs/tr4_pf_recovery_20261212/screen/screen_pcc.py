"""Screen A/B at the active PCC using frozen losses. Run with Python 3.10+.
No PowerFactory session. The original PF/outputs layout is required to rebuild.
"""
from pathlib import Path
from collections import defaultdict,Counter
import csv,hashlib,json,math

if not __debug__:
    raise RuntimeError("Do not disable the consistency checks")
D=Path(__file__).resolve().parent
O=D.parents[1]
ROOT=O.parent
OLD=O/'tr4_closeout_20261212'
HAND=ROOT/'TR4_T4_my-project/docs/study/results/pf_handover/T4'
W=O/'tr4_full_closure_20261211/step5'
Y=('Y0001','Y0010')
LIMIT=22.5
EPS=1e-6
MINE='GRID_35_MINE'
NEW='GRID_35_NEW'
inputs={}
def record(path):
    rel=path.relative_to(ROOT).as_posix()
    if rel not in inputs:
        inputs[rel]=hashlib.sha256(path.read_bytes()).hexdigest()
    return inputs[rel]
def get(path):
    record(path)
    with path.open(encoding='utf-8-sig',newline='') as f:
        yield from csv.DictReader(f)
def by(path,key):
    rows=list(get(path))
    idx={tuple(r[k] for k in key.split()):r for r in rows}
    assert len(idx)==len(rows)
    return idx
def write(name,rows):
    with (D/name).open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
def near(a,b,tol=1e-7):
    assert abs(a-b)<tol,(a,b)
def excess(v):
    return int(v>LIMIT+EPS)
def fmt(v):
    return f'{v:.9f}'
def build(name):
    return list(get(HAND/'build'/(name+'.csv')))
lines=build('line')
transformers=build('transformer')
switches=build('switch')
grids=build('external_grid')
sources=build('static_generator')
modes={z['mode_id']:z for z in get(HAND/'modes.csv')}
events={r['event_id']:r for r in get(HAND/'contingencies.csv') if r['set']=='formal'}
actions=defaultdict(list)
for r in get(HAND/'post_actions.csv'):
    actions[r['mode_id'],r['event_id']].append(r)

def topology(mode,event):
    closed={s['switch_id']:int(modes[mode][s['switch_id']]) for s in switches}
    failed=set()
    trigger=events[event]
    if trigger['kind']=='bus':
        failed.add(trigger['dead_bus'])
        for ident in trigger['breakers_tripped_at_fault'].split():
            closed[ident]=0
    policy=actions[mode,event]
    assert policy and len({r['references_after'] for r in policy})==1
    for i,r in enumerate(policy,1):
        assert int(r['step'])==i and r['allowed']=='1'
        if r['action']=='open':closed[r['switch']]=0
        elif r['action']=='close':closed[r['switch']]=1
        elif r['action']=='out_of_service':failed.add(r['switch'])
        else:assert r['action']=='none'
    off=failed|{s['element'] for s in switches if s['kind']=='element' and not closed[s['switch_id']]}
    graph=defaultdict(set)
    def link(u,v):
        if u in failed or v in failed:return
        graph[u].add(v)
        graph[v].add(u)
    for r in switches:
        if r['kind']=='bus_bus' and closed[r['switch_id']]:link(r['bus'],r['other_bus'])
    for r in lines:
        if r['line_id'] not in off:link(r['from_bus'],r['to_bus'])
    for r in transformers:
        if r['tr_id'] not in off:link(r['hv_bus'],r['lv_bus'])
    anchor,=[r for r in grids if closed[r['pcc_switch']]]
    meter=anchor['grid_id']
    assert meter==policy[0]['references_after']==modes[mode]['references']
    live={anchor['bus']}
    todo=list(live)
    while todo:
        for bus in graph[todo.pop()]:
            if bus not in live:
                todo.append(bus)
                live.add(bus)
    active=sorted(r['sgen_id'] for r in sources if r['bus'] in live)
    batt=[r for r in active if r.startswith('BESS_')]
    pv=[r for r in active if r.startswith('PV_')]
    assert len(pv)==len(batt) and len(batt) in (2,4)
    assert (len(batt)==2)==event.startswith('BUSFAULT_BUS_NEW_35_')
    assert (meter==NEW)==(event=='BUSFAULT_BUS_LOAD_35_I')
    return meter,batt,pv,live

plans=by(OLD/'soc_check_plan.csv','year hour')
old=by(OLD/'soc_check_PCC_excess.csv','year event hour')
ledger={r['path']:r['sha256']for r in get(OLD/'05_原始文件.csv')}
grid=by(OLD/'05_修正输入复验队列.csv','候选 年度 事故')
revisions={tag:by(OLD/f'soc_check_{tag}{n}.csv','series hour') for tag,n in [('A',34),('B',65)]}
assert len(plans)==17520 and len(old)==316 and len(grid)==44
changed=set()
for k,p in plans.items():
    assert float(p['dg_mw'])==float(p['wt_mw'])==0
    for tag,sched in revisions.items():
        b=float(p[tag+'_bess_mw'])
        change=b-float(p['bess_mw'])
        near(-change,float(p[tag+'_grid_mw'])-float(p['grid_mw']))
        assert (abs(change)>EPS)==(k in sched)
        if k in sched:
            changed.add(k)
            z=sched[k]
            for ch in 'ABCD':
                near(float(z['BESS_'+ch+'_p_mw']),b/4)
                near(float(z['PV_'+ch+'_p_mw']),float(p['pv_mw'])/4)
            assert float(z['source_bess_online'])==1
            near(float(z['GRID_35_MINE_p_mw']),float(p[tag+'_grid_mw']))
            assert float(z['GRID_35_NEW_p_mw'])==0

detail=[]
extra=[]
summary=[]
seen=set()
for case in get(OLD/'05_时序全工况.csv'):
    y,ev,mo=case['序列'],case['事件'],case['方式']
    if y not in Y:continue
    assert all(grid[tag,y,ev]['方式']==mo for tag in 'AB')
    meter,batt,pv,live=topology(mo,ev)
    n=len(batt)
    factor=n/4
    btags=' '.join(batt)
    ptags=' '.join(pv)
    d=dict(年度=y,事件=ev,方式=mo,实际并网点=meter,在网储能=btags,在网光伏=ptags,指令生效比例=factor)
    count=0
    stats=Counter()
    peaks={t:(-math.inf,0) for t in ['基线','A','B']}
    for ref in case['依据'].split(' | '):
        path=ROOT/ref
        assert ledger[ref]==record(path)
        historical=(y=='Y0001' and ev=='NONE')
        if historical:
            src=path.parent/'run_native.py'
            record(src)
            assert 'PCC = "GRID_35_MINE"' in src.read_text('utf-8-sig') and meter==MINE
        if ev!='NONE':
            side=path.with_suffix('.json')
            record(side)
            proof=json.loads(side.read_text('utf-8-sig'))
            assert proof['series']==y and proof['event']==ev and proof['mode']==mo
            assert proof['code']==proof['n_errors']==proof['n_warnings']==0 and proof['n_native_rows']==2190
        for line,r in enumerate(get(path),2):
            hour=r['hour']
            assert int(hour)==count
            count+=1
            k=y,ev,hour
            p=plans[y,hour]
            if historical:
                assert r['final_rc']=='0'
            else:
                assert r['native_valid']==r['topology_allowed']=='1'
                assert (r['series'],r['event'],r['mode'])==(y,ev,mo)
                assert r['pcc_ids']==r['references']==meter
                assert ev=='NONE' or r['native_method']=='ComStatsim'
                for bus in ('BUS_NEW_35_I','BUS_NEW_35_II','BUS_LOAD_35_I','BUS_LOAD_35_II','BUS_LOAD_10_I','BUS_LOAD_10_II'):
                    assert (float(r[bus+'_pu'] or 0)>.01)==(bus in live),(k,bus,r[bus+"_pu"],live)
            base=float(r['pcc_p_mw'])
            assert math.isfinite(base)
            if k in old:
                prev=old[k]
                assert prev['file']==ref and prev['mode']==mo
                near(float(prev['pf_pcc_mw']),base)
                near(float(prev['dispatch_grid_mw']),float(p['grid_mw']))
                assert k not in seen
                seen.add(k)
            assert (k in old)==bool(excess(base))
            assert not excess(base) or not float(r.get('unsupplied_load_mw',0))
            values={'基线':base}
            for tag in 'AB':
                delta=float(p[tag+'_bess_mw'])-float(p['bess_mw'])
                estimate=base-factor*delta
                assert abs(estimate-(base+factor*(float(p[tag+'_grid_mw'])-float(p['grid_mw']))))<1.e-7
                if ev=='NONE':
                    near(estimate,float(p[tag+'_pcc_frozen_loss_mw']))
                values[tag]=estimate
            for t,v in values.items():
                stats[t+'超限数']+=excess(v)
                if v>peaks[t][0]:peaks[t]=(v,int(hour))
                if t=='基线':continue
                stats[t+'消除数']+=excess(base) and not excess(v)
                stats[t+'新增数']+=excess(v) and not excess(base)
                stats[t+'改动数']+=abs(v-base)>EPS
                stats[t+'新增反送数']+=base>=-.001 and v<-.001
            if k not in old and (y,hour) not in changed:continue
            changes=dict(小时=int(hour),时间=r['timestamp'],**d,基线计划购电_MW=p['grid_mw'],基线储能_MW=p['bess_mw'],基线光伏_MW=p['pv_mw'],
                基线PF进口_MW=fmt(base),基线超限=excess(base),基线失电_MW=r.get('unsupplied_load_mw',''),
                基线支路负载率最大_pct=r.get('max_branch_load_pct',''),基线PCC依据='首年脚本固定' if historical else 'PF输出字段',
                基线方法='归档逐时潮流' if ev=='NONE' else '归档ComStatsim')
            for tag in 'AB':
                delta=float(p[tag+'_bess_mw'])-float(p['bess_mw'])
                estimate=values[tag]
                item=dict(计划储能变化_MW=fmt(delta),有效储能变化_MW=fmt(factor*delta),估算进口_MW=fmt(estimate),
                    超限=excess(estimate),超出量_kW=round(max(0.,estimate-LIMIT)*1000,6),
                    相对限额余量_kW=round((LIMIT-estimate)*1000,6))
                changes.update({tag+'_'+field:value for field,value in item.items()})
            changes.update(B_计划起点SOC=p['B_soc_start'],B_计划末端SOC=p['B_soc_end'],适用条件='原口径按在网储能折算' if n==2 else ('备用并网点限额待确认' if meter==NEW else '矿区并网点'),原生表=ref,原生表行号=line)
            (detail if k in old else extra).append(changes)
    assert count==8760
    d['小时样本']=count
    for tag in ('基线','A','B'):
        d[tag+'峰值_MW']=fmt(peaks[tag][0])
        d[tag+'峰值小时']=peaks[tag][1]
    d.update(stats)
    summary.append(d)
assert len(summary)==22 and seen==set(old)
assert len(detail)==316
assert len(extra)+sum((r['年度'],str(r['小时'])) in changed for r in detail)==len(changed)*11
assert all(not r['A_超限'] and not r['B_超限'] for r in extra)
assert not any(r[t+'新增数'] or r[t+'新增反送数'] for r in summary for t in 'AB')
assert sum(r['B_超限'] for r in detail)==226
assert sum(r['B_超限'] for r in detail if r['实际并网点']==NEW)==31
sort=lambda row:(row['年度'],row['小时'],row['事件'])
write('PCC_原超限316点.csv',sorted(detail,key=sort))
write('PCC_其余变更点.csv',sorted(extra,key=sort))
write('PCC_两年度22组汇总.csv',summary)
queue=[]
for y in Y:
    for h in sorted({r['小时'] for r in detail if r['年度']==y and r['B_超限']}):
        group=[r for r in detail if r['年度']==y and r['小时']==h and r['B_超限']]
        group.sort(key=lambda r:float(r['B_估算进口_MW']),reverse=True)
        ctrl=group[0]
        row=dict(年度=y,小时=h,时间=ctrl['时间'],需核事故数=len(group),
            矿区口数=sum(r['实际并网点']==MINE for r in group),
            新能源站口数=sum(r['实际并网点']==NEW for r in group),
            基线支路超过110pct数=sum(float(r['基线支路负载率最大_pct'])>110 for r in group),
            B计划末端SOC=ctrl['B_计划末端SOC'],B最大估算进口_MW=ctrl['B_估算进口_MW'],
            B最大估算缺口_kW=ctrl['B_超出量_kW'],事故清单=' | '.join(r['事件'] for r in group))
        queue.append(row)
assert len(queue)==51 and sum(r['需核事故数'] for r in queue)==226
assert sum(r['基线支路超过110pct数'] for r in queue)==124
assert sum(r['需核事故数'] for r in queue if float(r['B计划末端SOC'])==.3)==198
write('PCC_B候选事故复验51时刻.csv',sorted(queue,key=lambda r:-r['B最大估算缺口_kW']))
for f in (W/'step5_native.py',W/'n1_batched.py',ROOT/'TR4_T4_my-project/docs/study/powerfactory/scripts/controlled_state.py'):record(f)
write('PCC_输入摘要.csv',[dict(相对工程根目录=k,SHA256=v) for k,v in sorted(inputs.items())])
print('OK',len(summary)*8760,'original',len(detail),'additional',len(extra),'changed hours',len(changed))
for y in Y:
    for name,selector in [('正常',lambda r:r['事件']=='NONE'),('事故',lambda r:r['事件']!='NONE')]:
        group=[r for r in detail if selector(r) and r['年度']==y]
        print(y,name,len(group),sum(r['B_超限']for r in group),max(float(r['B_估算进口_MW'])for r in group))
print('control',max(detail,key=lambda r:float(r['B_估算进口_MW'])))
print('B event',Counter(r['事件']for r in detail if r['B_超限']))
print('changed A/B',Counter((r['事件']=='NONE',float(r['A_有效储能变化_MW'])!=0,float(r['B_有效储能变化_MW'])!=0)for r in detail))
print('B hours',[(y,len({r['小时']for r in detail if r['年度']==y and r['B_超限']}))for y in Y])
print('B excess min',min(r['B_超出量_kW']for r in detail if r['B_超限']))
print('changed counts',sum(r['A改动数'] for r in summary),sum(r['B改动数'] for r in summary))
