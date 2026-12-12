"""E3. Offline relay screening only. No PowerFactory library or equipment is modified."""
import csv
import json
import math
from collections import defaultdict, Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
RERUN = HERE.parents[1] / 'tr4_archive/TR4-PF-v0.11-2026-12-11/docs/study/powerfactory/reruns'
BASE = RERUN / '2026-12-10/route-v0.11'
D2, D6 = BASE / 'd2_scheme2_single', BASE / 'd6_time_chain'
SET = HERE.parent / 'e2_scheme2_vcoc/settings.csv'
STATE = ('state', 'section', 'limit_pu')
CASE = STATE + ('bus', 'fault', 'sample')
PHASE = {'3ph', '2ph', '2phg'}
YES = 'True'


def rows(path):
    with path.open(encoding='utf-8-sig', newline='') as handle:
        for line, row in enumerate(csv.DictReader(handle), 2):
            yield {**row, '_line': line}


def write(folder, name, data):
    assert data, name
    with (folder/name).open('w', newline='', encoding='utf-8-sig') as out:
        writer = csv.DictWriter(out, fieldnames=list(data[0]), lineterminator='\n')
        writer.writeheader()
        writer.writerows(data)


def key(r, fields):
    return tuple(r[k] for k in fields)


def index(path, fields):
    ans = {}
    for row in rows(path):
        k = key(row, fields)
        assert k not in ans, (path, k)
        ans[k] = row
    return ans


def stages(bus, fault, tie):
    """Time from inception, never a sum of all upstream delays."""
    if fault not in PHASE:
        return [('ZERO', '', None, '须另核零序及选线', None)]
    n = bus[-1]
    if bus[0] not in 'SLFX':
        return [('DIFF_'+bus, '', .03, '集电线两端及本源', None)]
    plan = []
    if bus[0] == 'X':
        plan.append(('FX'+n, 'X'+n, .2, 'FX'+n, 1.5))
    if bus[0] in 'XF':
        plan.append(('LF'+n, 'F'+n, .4, 'LF'+n, 1.5 if bus[0]=='F' else 1.2))
    if bus[0] in 'SL':
        plan.append(('BUS_'+bus, '', .03, bus+'母差区内全部电源支路', None))
    if bus[0] in 'XFL':
        sensitivity = 1.3 if bus[0]=='L' else 1.2
        plan.extend([('T'+n+'H', 'L'+n, .6, 'T'+n+'低压侧', sensitivity),
                     ('T'+n+'H', 'L'+n, .8, 'T'+n+'两侧', sensitivity)])
    if tie:
        plan.append(('BC35', 'S'+n, 1., 'BC35', 1.3 if bus[0]=='S' else 1.2))
    return plan


def screen(case, relay, target, ksen, settings, measures):
    out = dict(setting_line='', measurement_line='', ct_bus='', pt_bus='', ct_a='', pickup_a='',
               pt_vpp_pu='', pt_v2_pu='', forward='', direction_ok='', i_pickup='', u_gate_040='',
               i_ratio='', required_ratio='', u_sens_ok='', static_pickup='', sensitivity_ok='',
               e2_element_ok='', e2_path_ok='', static_ok='', reason='')
    if ksen is None:
        out['reason'] = '单相接地缺零序时序' if relay=='ZERO' else '缺差动量、制动量及装置动作记录'
        return out
    setting = settings[case[:3]+(relay,target)]
    m = measures[case+(relay,)]
    assert setting['principle'] == ('DIR_VCOC' if relay=='BC35' else 'VCOC' if relay.startswith('T') else 'OC')
    if relay.startswith('T'):
        assert (m['ct_bus'], m['pt_bus']) == ('S'+relay[1], 'L'+relay[1])
    pickup = float(setting['pickup_a'])
    current, voltage = float(m['ct_a']), float(m['pt_vpp_pu'])
    assert math.isfinite(current) and math.isfinite(voltage) and pickup>0
    directional = relay=='BC35'
    correct = not directional or (m['forward']==YES)==(target=='S2')
    voltage_control = setting['principle']!='OC'
    u_gate = not voltage_control or voltage < .4
    u_sens = not voltage_control or voltage*1.3 <= .4
    live = setting['applicable']==YES
    ratio = current/pickup
    start = live and correct and current>=pickup and u_gate
    sen = ratio>=ksen and u_sens
    ok = start and sen and setting['path_ok']==YES and setting['element_ok']==YES
    why = []
    if not live:
        why.append('无对侧供电通路')
    else:
        if not correct: why.append('方向不符')
        if current<pickup: why.append('电流未拾取')
        elif ratio<ksen: why.append('电流灵敏度不足')
        if not u_gate: why.append('低压未开放，负序开放待核')
        elif not u_sens: why.append('低压灵敏度不足')
        if setting['element_ok']!=YES: why.append('E2单项不满足')
        if setting['path_ok']!=YES: why.append('E2未通过成组配合')
    out.update(setting_line=setting['_line'], measurement_line=m['_line'],
               **{x:m[x] for x in ['ct_bus','pt_bus','ct_a','pt_vpp_pu','pt_v2_pu','forward']},
               pickup_a=setting['pickup_a'],direction_ok=correct if directional else '',
               i_pickup=current>=pickup,u_gate_040=u_gate if voltage_control else '',
               i_ratio=round(ratio,8), required_ratio=ksen,u_sens_ok=u_sens if voltage_control else '',
               static_pickup=start,sensitivity_ok=sen,e2_element_ok=setting['element_ok'],
               e2_path_ok=setting['path_ok'],static_ok=ok,reason='；'.join(why) or '静态条件满足')
    return out


def execute(folder=HERE):
    settings = index(SET, STATE+('relay','target_bus'))
    measures = index(D2/'relay_measurements.csv',CASE+('relay',))
    topo = index(D2/'state_topology.csv',STATE)
    faults = index(D2/'faults.csv',CASE)
    assert len(faults)==4928 and len(topo)==10
    old = json.loads((D6/'verification.json').read_text(encoding='utf-8-sig'))['nominal_worst_with_failure']
    assert old['relay']=='BC35' and float(old['nominal_clear_s'])==1.31
    old_timing = [r for r in rows(D6/'fault_clearance_times.csv') if r['scheme']=='2' and r['normal_zone_for_state']==YES]
    old_match = {key(r,('state','section','fault_bus','fault','relay')):r for r in old_timing}
    gaps = [dict(d6_line=r['_line'],**{k:r[k] for k in ('state','fault_bus','fault','relay','solved_samples','samples')},
                 reason='D6旧方式未进入D2，缺同方式CT/PT与配合，保留缺口') for r in old_timing if r['state'] not in {s[0] for s in topo}]
    detail, budgets, refused, control = [], [], [], []
    for case, f in faults.items():
        state, sec, lim, bus, fault, sample = case
        cfg = topo[case[:3]]
        assert cfg['bc10']=='0' and bus in cfg['buses'].split('|') and f['converged']==YES
        sources = sorted(set(cfg['ess_online'].split('|')) & set(cfg['buses'].split('|')))
        local = ('ESS2' if bus[-1]=='1' else 'ESS4') if bus[0] in 'SLFX' else None
        assert sources
        path = stages(bus,fault,cfg['bc35']=='1')
        label = {**dict(zip(CASE,case)), 'fault_line':f['_line'],'island_sources':'+'.join(sources)}
        for ix, (relay, target, delay, trip, req) in enumerate(path):
            role = ('无相保护时序' if delay is None else '主保护' if ix==0 else '主保护拒动' if ix==1 else '逐级后备校核')
            stat = screen(case, relay, target, req, settings, measures)
            old_relay = relay if delay!=.6 else 'T'+bus[-1]+'L'
            legacy = old_match.get((state,sec,bus,fault,old_relay),{}) if lim=='1.5' and relay!='BC35' else {}
            if lim=='1.5' and relay=='BC35' and bus.startswith('S'):
                legacy = old_match[(state,sec,bus,fault,relay)]
            remaining = ''
            if relay=='BC35' and local in sources:
                remaining=local
            if relay=='ZERO' or relay.startswith('DIFF_'):
                remaining='待核'
            # Any stage is a counterfactual if all earlier outputs fail to clear.
            record = dict(**label,d6_comparison_line=legacy.get('_line',''),role=role,relay=relay,target=target,
                          stage_s=delay if delay is not None else '',command=trip,local_after_open=remaining,
                          **stat,output_log='缺',breaker_log='缺',clearance_proven=False)
            detail.append(record)
            if ix==1 or (ix==0 and len(path)==1):
                if ix==0:
                    problem = '接地时序未给出' if delay is None else '无同口径上一级后备'
                elif remaining:
                    problem = '仅开母联仍有本段电源，缺联跳记录'
                else:
                    problem = '缺实际出口、开断和PCS时标'
                refused.append(dict(**label,primary=path[0][0],backup=relay if ix else '',
                                    backup_row=len(detail)+1 if ix else '',static_result=stat['reason'] if ix else '',
                                    remaining_source=remaining,missing=problem,clearance_proven=False))
            if delay is None: continue
            for failure in (False,True):
                nominal=round(delay+.06+(.25 if failure else 0),2)
                missing = []
                if stat['static_ok'] is not True: missing.append(stat['reason'])
                if remaining and remaining!='待核': missing.append('须联跳'+remaining)
                if failure: missing.append('缺失灵启动、替代出口及联跳')
                missing.append('缺出口、开断和PCS端电压时标')
                budget=dict(**label,detail_line=len(detail)+1,role=role,relay=relay,stage_s=delay,
                            breaker_failure=failure,budget_s=nominal,margin_to_2s=round(2.-nominal,2),
                            static_ok=stat['static_ok'],missing='；'.join(missing),clearance_proven=False)
                budgets.append(budget)
                if relay=='BC35' and bus.startswith('S') and failure:
                    control.append(dict(**budget, measurement_line=stat['measurement_line'],ct_a=stat['ct_a'],
                                        pickup_a=stat['pickup_a'],pt_vpp_pu=stat['pt_vpp_pu'],forward=stat['forward'],
                                        path_ok=stat['e2_path_ok'],local_after_open=remaining,
                                        sources_if_bc35_fails=label['island_sources']))
    assert len(refused)==len(faults) and len(control)==264
    assert all(r['clearance_proven'] is False for r in budgets)
    write(folder,'fault_clearance_times.csv',detail)
    write(folder,'pcs_2s_margins.csv',budgets)
    write(folder,'primary_refusal.csv',refused)
    write(folder,'bc35_failure.csv',control)
    write(folder,'legacy_gaps.csv',gaps)
    group = defaultdict(list)
    for r in detail:
        group[key(r, STATE+('bus','fault','relay','stage_s'))].append(r)
    groups = []
    for k, arr in group.items():
        a = arr[0]
        quantitative = [x for x in arr if x['measurement_line']]
        low = min(quantitative,key=lambda x:float(x['ct_a'])) if quantitative else None
        groups.append(dict(zip(STATE+('bus','fault','relay','stage_s'),k)) | dict(
            n=len(arr),static_starts=sum(r['static_pickup'] is True for r in arr),
            static_ok=sum(r['static_ok'] is True for r in arr),min_ct_a=low['ct_a'] if low else '',
            controlling_line=low['measurement_line'] if low else '',pickup_a=a['pickup_a'],
            local_after_open=a['local_after_open'],reasons=' / '.join(sorted(set(r['reason'] for r in arr)))))
    write(folder,'by_fault.csv',groups)
    focus=[r for r in control if key(r,('state','section','limit_pu','bus','fault'))==('I01_2ESS','1','1.5','S1','3ph')]
    assert len(focus)==11 and min(r['margin_to_2s'] for r in budgets)==.69
    result = dict(faults=len(faults),stages=len(detail),budgets=len(budgets),d6_without_d2=len(gaps),
                  nominal_critical=min(focus,key=lambda r:float(r['ct_a'])),cleared_with_records=0)
    for limit in ('1.5','1.1'):
        subset=[r for r in detail if r['limit_pu']==limit]
        backs=[r for r in subset if r['role']=='主保护拒动']
        valid=[r for r in budgets if r['limit_pu']==limit and r['static_ok'] is True and not r['breaker_failure'] and
               not detail[r['detail_line']-2]['local_after_open']]
        result[limit]=dict(refusal_paths=len(backs),static_ok=sum(r['static_ok'] is True for r in backs),
                           static_with_source_isolation=sum(r['static_ok'] is True and not r['local_after_open'] for r in backs),
                           without_backup=len(faults)//2-len(backs),
                           min_static_only_margin=min((r['margin_to_2s'] for r in valid),default=None),
                           statuses=dict(Counter(r['reason'] for r in backs)))
    (folder/'verification.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return result


if __name__=='__main__':
    print(json.dumps(execute(),ensure_ascii=True,indent=2))
