"""Audit the archived S2 relay paths. No engine or external packages required."""
from pathlib import Path
from collections import defaultdict,Counter
import csv,hashlib,json,math

HERE=Path(__file__).resolve().parent
OUT=HERE.parents[1]
PF=OUT/'tr4_full_closure_20261211/step78'
E2=OUT/'tr4_v03_20261211/e2_scheme2_vcoc'
FIT=OUT/'tr4_closeout_20261212/s2_refit'
D2=OUT/'tr4_archive/TR4-PF-v0.11-2026-12-11/docs/study/powerfactory/reruns/2026-12-10/route-v0.11/d2_scheme2_single'
inputs={}
def load(p):
    b=p.read_bytes()
    inputs[p.relative_to(OUT).as_posix()]=hashlib.sha256(b).hexdigest()
    if p.suffix=='.json':
        return json.loads(b.decode('utf-8-sig'))
    with p.open(encoding='utf-8-sig',newline='') as f:
        return [dict(r,line=i) for i,r in enumerate(csv.DictReader(f),2)]
def save(name,records):
    with (HERE/name).open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(records[0]))
        w.writeheader()
        w.writerows(records)
def key(r):
    return r['state'],r['side'],r['limit_pu']
def pair_key(r):
    return (*key(r),r['lower'],r['upper'],r['lower_setting_A'])
def same(a,b):
    return math.isclose(float(a),float(b),abs_tol=1e-7,rel_tol=0)
def contains(lo,x,hi):
    return float(lo)-1e-7<=float(x)<=float(hi)+1e-7
def ref_key(r):
    return r['state'],r['location'][-1],str(r['limit'])
if not __debug__:
    raise RuntimeError('Run without -O')
chains=load(E2/'chains.csv')
base=load(E2/'settings.csv')
sets={(*key(r),r['relay']):r for r in base if r['applicable']=='True'}
coord={(*key(r),r['upstream']):r for r in load(E2/'coordination.csv') if r['applicable']=='True'}
remote=[r for r in load(E2/'remote.csv') if r['applicable']=='True']
native=load(PF/'s2_native_settings.json')
faults=load(PF/'s2_native_faults.json')
traces=load(PF/'s2_native_trace.json')
pairs=load(FIT/'s2_coordination_summary.csv')
raw=load(FIT/'s2_coordination_boundary.csv')
ct=load(D2/'relay_measurements.csv')
assert (len(chains),len(sets),len(coord),len(remote),len(native))==(14,48,34,48,8)
assert (len(pairs),len(raw),len(faults),len(traces))==(40,2574,256,92)
groups=defaultdict(list)
for r in raw:
    assert r['status']=='solved' and int(r['post_boundary_numeric_gaps'])==0
    groups[pair_key(r)].append(r)
    for label in ('lower','upper'):
        line=int(r[label+'_source_line'])
        m=ct[line-2]
        assert (m['state'],m['limit_pu'],m['bus'],m['fault'],m['sample'],m['relay'])==(
            r['state'],r['limit_pu'],r['location'],r['fault'],r['sample'],r[label])
        assert abs(float(m['ct_a'])-float(r['initial_'+label+'_A']))<.003
assert set(groups)=={pair_key(r) for r in pairs}
fixed={}
pair_detail=[]
for r in pairs:
    block=groups[pair_key(r)]
    active=[b for b in block if b['required_open_upper_1p1_A']]
    low=max([float(r['load_floor_A'])]+[float(b['required_open_upper_1p1_A']) for b in active])
    assert len(block)==int(r['total']) and len(active)==int(r['count_with_open_gate'])
    assert same(low,r['required_min_A'])
    k=key(r)
    down=sets[(*k,r['lower'])]
    up=sets[(*k,r['upper'])]
    weak=ct[int(r['weak_source_line'])-2]
    hi=float(weak['ct_a'])/float(up['required_sensitivity'])
    assert same(hi,r['near_ceiling_A']) and same(hi,up['independent_upper_a'])
    assert (weak['state'],weak['limit_pu'],weak['relay'],weak['bus'])==(r['state'],r['limit_pu'],r['upper'],up['target_bus'])
    assert (low<=hi)==(r['measured_window']=='True')
    is_fixed=same(down['pickup_a'],r['lower_setting_A'])
    name=r['upper'] if r['upper']!='BC35' else 'BC35_S'+r['side']
    actual=native[name]['setting_primary_a']
    assert abs(actual-float(up['pickup_a']))<.001
    assert contains(low,actual,hi)==contains(low,up['pickup_a'],hi)
    scale=float(coord[(*k,r['upper'])]['scale'])
    amp_floor=1.1*scale*float(r['lower_setting_A'])
    if is_fixed:
        assert same(amp_floor,coord[(*k,r['upper'])]['required_at_candidate_a'])
        fixed[(*k,r['upper'])]=r
    pair_detail.append(dict(方式=k[0],段=k[1],限流倍数=k[2],下级=r['lower'],上级=r['upper'],
        原表行=r['line'],边界点数=len(block),存在上级许可的边界组数=len(active),下级输入_A=r['lower_setting_A'],
        下级为原候选=is_fixed,上级原候选_A=up['pickup_a'],上级PF一次读回_A=actual,延拓下限_A=low,
        灵敏上限_A=hi,延拓有窗=low<=hi,上级原候选在窗=contains(low,up['pickup_a'],hi),
        E2级差下限_A=amp_floor,合并后上级原候选在窗=contains(max(amp_floor,low),up['pickup_a'],hi),
        下级继保表行=down['line'],上级继保表行=up['line'],弱馈CT原始行=weak['line']))
assert len(fixed)==34
save('S2_40组逐级复核.csv',pair_detail)
trace_lines=defaultdict(list)
evidence=[]
for i,t in enumerate(traces,1):
    k=ref_key(t)
    matches=[(j,a) for j,a in enumerate(faults,1) if ref_key(a)==k and a['location']==t['location'] and a['fault']==t['fault']]
    assert len(matches)==1
    j,a=matches[0]
    assert a['valid'] and not a['warnings'] and not a['errors'] and not a['rc']
    assert t['trace']['code']==0 and not t['trace']['remaining_step']
    trace_lines[k].append(t)
    exp={'X':'FX'+k[1] if t['variation']=='normal' else 'LF'+k[1],'F':'LF'+k[1],'L':'T'+k[1]+'H','S':''}[t['location'][0]]
    changes=t['confirmed_open']
    if exp:
        assert [q[1] for q in changes]==[exp] and not t['source_paths_after']
    else:
        assert not changes and t['source_paths_after']
    evidence.append(dict(方式=k[0],段=k[1],限流倍数=k[2],位置=t['location'],类型=t['fault'],试验=t['variation'],
        静态记录序号=j,追踪序号=i,确认分位=' '.join(q[1] for q in changes),
        分位毫秒=' '.join(str(round(1000*q[0],3)) for q in changes),
        剩余电源=' '.join(t['source_paths_after']),电源路径清除=not t['source_paths_after']))
save('S2_92次动作对应.csv',evidence)
assert set(trace_lines)=={key(a) for a in chains}
path_detail=[]
for path in chains:
    k=key(path)
    names=path['active_chain'].split('>')
    inst=[sets[(*k,n)] for n in names]
    pairset=[fixed[(*k,n)] for n in names[1:]]
    assert all(same(p['lower_setting_A'],dev['pickup_a']) and dev['relay']==p['lower'] for p,dev in zip(pairset,inst))
    assert all(abs(native[n if n!='BC35' else n+'_S'+k[1]]['setting_primary_a']-float(dev['pickup_a']))<.001 for n,dev in zip(names,inst))
    fail=[p['upper'] for p,dev in zip(pairset,inst[1:]) if not contains(p['required_min_A'],dev['pickup_a'],p['near_ceiling_A'])]
    assert inst[0]['element_ok']=='True'
    ratio=[n for n in names[1:] if coord[(*k,n)]['ratio_ok']=='False']
    remote_fail=[r['relay']+'-'+r['target_bus'] for r in remote if key(r)==k and (r['current_ok']=='False' or r['voltage_ok']=='False')]
    combined=not (fail or ratio or remote_fail)
    assert combined==(path['fixed_candidate_ok']=='True')
    logs=trace_lines[k]
    bus=[r for r in logs if r['location'].startswith('S')]
    assert len(logs)-len(bus)==5
    assert {(x['location'][0],x['variation']) for x in logs if x not in bus}=={
        ('X','normal'),('X','refuse_FX'),('X','fail_FX'+k[1]),('F','normal'),('L','normal')}
    assert all(x['fault']=='3PH' for x in logs)
    path_detail.append(dict(方式=k[0],段=k[1],限流倍数=k[2],带电保护路径=path['active_chain'],母联供电条件=path['bc_path'],
        固定候选逐级落窗=not fail,超窗元件=' '.join(fail),原级差不足=' '.join(ratio),远后备不足=' '.join(remote_fail),
        固定候选合并静态条件满足=combined,E2允许重选时有窗=path['feasible_with_retuning'],
        三相XFL电源切清数=5,三相S仍馈入数=len(bus),原链表行=path['line'],原逐对窗口行=' '.join(str(q['line']) for q in pairset)))
save('S2_14条带电段路径.csv',path_detail)
out=dict(pairs=len(pairs),boundaries=len(raw),with_window=sum(x['延拓有窗'] for x in pair_detail),
         fixed_pairs=len(fixed),pf_trace_count=len(evidence),cleared=sum(x['电源路径清除'] for x in evidence),limits={},source_sha256=inputs)
for limit in ('1.5','1.1'):
    group=[x for x in path_detail if x['限流倍数']==limit]
    out['limits'][limit]=dict(paths=len(group),fixed_gate=sum(v['固定候选逐级落窗'] for v in group),
        fixed_combined=sum(v['固定候选合并静态条件满足'] for v in group),E2_retune=sum(v['E2允许重选时有窗']=='True' for v in group),
        XFL_cleared=sum(v['三相XFL电源切清数'] for v in group),S_remaining=sum(v['三相S仍馈入数'] for v in group))
out['alt_t_tests']=sum(not row['下级为原候选'] for row in pair_detail)
out['max_pf_vs_fixed_A']=max(abs(native[n if n!='BC35' else 'BC35_S'+s]['setting_primary_a']-float(r['pickup_a'])) for (mode,s,limit,n),r in sets.items())
out['fixed_pair_matches']=sum(row['下级为原候选'] and row['上级原候选在窗'] for row in pair_detail)
print(out['limits'],out['max_pf_vs_fixed_A'],out['fixed_pair_matches'])
(HERE/'S2_summary.json').write_text(json.dumps(out,indent=2,ensure_ascii=False),encoding='utf-8')
