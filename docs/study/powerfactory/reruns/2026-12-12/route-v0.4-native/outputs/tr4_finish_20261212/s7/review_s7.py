"""Read all 78 S7 F2 RMS records. This script never opens a PF session."""
from collections import Counter, defaultdict
from pathlib import Path
import csv
import hashlib
import json
import math
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
OUT = HERE.parents[1]
SOURCE = OUT / 'tr4_final_validation_20261211' / 's7_f2_resistance'
INDEX = OUT / 'tr4_closeout_20261212' / 's7_protect_逐次时序.csv'
LIMIT = 11000 / math.sqrt(3) / 10.5


def save(name, rows):
    with (HERE / name).open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def first(t, flag):
    return float(t[flag][0]) if flag.any() else None


def latest_start(t, flag):
    # Start of the final contiguous interval satisfying the recovery tests.
    if not flag[-1]:
        return None
    return float(t[np.where(~flag)[0][-1]+1]) if (~flag).any() else float(t[0])


def span(t, flag):
    edges = np.diff(np.r_[0, flag.astype(int), 0])
    return max(t[np.flatnonzero(edges == -1)-1] - t[np.flatnonzero(edges == 1)], default=0.0)


def formatted(value):
    return None if value is None else round(float(value),6)


def check_trace(number, row):
    p = SOURCE / row['依据']
    record = json.loads(p.read_text(encoding='utf-8-sig'))
    wave = p.parent / record['trace']
    df = pd.read_csv(wave, compression='gzip', float_precision='round_trip')
    t = (df.time_s.to_numpy() - 0.5) * 1000
    interval = float(row['步长_ms'])
    device = row['位置']
    settings = record['settings'][device]
    assert record['fault_readback']['R_f'] == float(row['电阻_ohm'])
    assert record['fault_readback']['code'] == {'LL':1, 'LLG':3}[row['故障']]
    assert record['expected'] == device and record['qualified_calc']
    assert abs(interval - 1000 * record['dt_s']) < .00001
    assert abs(float(row['观察_ms']) - t[-1]) < .00001
    assert np.all(np.diff(t) >= -1e-7) and np.max(np.diff(t)) <= interval + 1e-5
    assert not record['numerical_warnings'] and not (df.PCS_trip > .5).any()
    assert all(c['rc'] == 0 and not c['errors'] for c in record['commands'])
    warnings = [(c['command'].split()[0], w) for c in record['commands'] for w in c['warnings']]
    pmax = [stage for stage,w in warnings if 'Pmax' in w and '4.74 MW' in w and '0.08 MW' in w]
    assert pmax == ['ComLdf','ComInc']
    assert sum('在平衡潮流下进行不平衡仿真的初始化' in w for _,w in warnings)==1
    lost = [w for stage,w in warnings if stage == 'ComSim' and '区域未供电' in w]
    assert len(warnings) == 3 + len(lost)
    faulted = t >= -1e-6
    opened = first(t, faulted & (df[device+'_closed'].to_numpy() < .5))
    sent = first(t, faulted & (df[device+'_trip'].to_numpy() > .5))
    permit = first(t, faulted & (df[device+'_permit'].to_numpy() > .5))
    sample_end = opened if opened is not None else t[-1]
    active = faulted & (t <= sample_end + 1e-6)
    abc = df[['ES2_I'+ph for ph in 'ABC']].to_numpy()
    peak = float(1000 * np.abs(abc[active]).max())
    assert abs(peak - float(row['储能峰值_A'])) < 1e-6 and peak < LIMIT
    assert len(lost) == int(opened is not None)
    assert len(record['generated_events']) == int(sent is not None)
    if sent is not None:
        event = record['generated_events'][0]
        assert event['target'] == ('BC10' if device=='BC10' else 'LF2_cut')
        assert abs((event['time_s']-.5)*1000 - sent) < .6
        assert permit is not None
        assert abs(sent - permit - 1000*settings['timer_s']) < 1.01
    if opened is not None:
        assert abs(opened - sent - 1000*settings['breaker_delay_s']) < .6
    for v,k in [(opened,'分位_ms'),(sent,'跳令_ms'),(permit,'首次欠压许可_ms')]:
        assert (v is None and not row[k]) or abs(v - float(row[k])) < 1e-5
    # BC10's own simultaneous relay channels on the main-protection run.
    bc_valid = (active & (df.BC10_oc.to_numpy()>.5) & (df.BC10_permit.to_numpy()>.5)
                & (df[['BC10_fwd_'+ph for ph in 'ABC']].to_numpy()>.5).any(axis=1))
    bc_span = span(t,bc_valid)
    if device == 'LF2':
        assert not (df.BC10_trip>.5).any() and not (df.BC10_closed<.5).any()
    recovered = residual_time = residual_before = residual_after = last_moment = next_moment = None
    good = np.zeros(len(df),bool)
    if opened is not None:
        current = np.abs(df[[device+'_I'+ph for ph in 'ABC']].to_numpy()).max(axis=1)*1000
        isolated = df.U_F2.to_numpy()<.05
        residual_time = latest_start(t,(t>=opened)&isolated)
        second = df.U_L2.to_numpy()>=.90 if device=='LF2' else df.U_L2.to_numpy()<.05
        good = ((t>=opened+25-1e-6)&(current<.01)&(df.U_L1.to_numpy()>=.9)
                &(df.U_L1.to_numpy()<=1.1)&(df.Motor1_speed.to_numpy()>=.9)&isolated&second)
        recovered = latest_start(t,good)
        assert bool(recovered is not None) == (row['原判据']=='pass')
    if t[-1] > 2000:
        left = np.flatnonzero(t<=2000)[-1]
        right = np.flatnonzero(t>=2000)[0]
        last_moment,next_moment = t[left],t[right]
        residual_before,residual_after = df.U_F2.iloc[left],df.U_F2.iloc[right]
        assert residual_before>.05 and residual_after>.05
    key = (row['故障'],device,row['门组合'],float(row['电阻_ohm']))
    info = dict(原表数据序号=number,故障=key[0],位置=key[1],门组合=key[2],电阻_ohm=key[3],
                步长_ms=interval,故障后观察_ms=round(t[-1]),许可_ms=formatted(permit),
                跳令_ms=formatted(sent),分位_ms=formatted(opened),
                剩余记录_ms=formatted(t[-1]-opened if opened is not None else None),
                同次BC10综合条件最长_ms=formatted(bc_span),
                额定定时减采样时长_ms=formatted(600-bc_span if device=='LF2' else None),
                F2持续低于0点05_ms=formatted(residual_time),
                全部恢复条件末段起点_ms=formatted(recovered),
                两秒前样本_ms=formatted(last_moment),两秒前F2_pu=formatted(residual_before),
                两秒后样本_ms=formatted(next_moment),两秒后F2_pu=formatted(residual_after),
                峰值_A=formatted(peak),Pmax提示次数=len(pmax),平衡初始化提示次数=1,
                仿真未供电提示次数=len(lost),记录状态=row['状态'],原记录=row['依据'],
                记录SHA256=sha(p),录波SHA256=sha(wave))
    return key,info,record,df


def main():
    with INDEX.open(encoding='utf-8-sig',newline='') as f:
        src=list(csv.DictReader(f))
    assert len(src)==78
    groups=defaultdict(list)
    comparisons=[]
    detail=[]
    for i,row in enumerate(src,1):
        key,r,record,wave=check_trace(i,row)
        detail.append(r)
        groups[key].append(r)
        if r['故障后观察_ms']==2700:
            match,=[item for item in groups[key] if item['步长_ms']==r['步长_ms'] and item['故障后观察_ms']==1900]
            _,_,old,short=check_trace(match['原表数据序号'],src[match['原表数据序号']-1])
            for k in ('settings','fault_readback','input_events','dt_s'):
                assert old[k]==record[k]
            assert short.columns.equals(wave.columns)
            # A forced short-run end step may replace the next full step.
            n=len(short)-1
            old_data=short.to_numpy()[:n]
            new_data=wave.to_numpy()[:n]
            diff=float(np.max(np.abs(old_data-new_data)))
            assert diff < 1e-7
            comparisons.append(dict(短窗序号=match['原表数据序号'],长窗序号=i,
                故障=key[0],位置=key[1],电阻_ohm=key[3],可比行=n,可比列=len(short.columns),
                至故障后_ms=round((short.time_s.iloc[n-1]-.5)*1000,6),全部同名列最大绝对差=diff,
                长窗分位_ms=r['分位_ms'],两秒前F2_pu=r['两秒前F2_pu'],两秒后F2_pu=r['两秒后F2_pu'],
                F2持续低于0点05_ms=r['F2持续低于0点05_ms'],全部恢复条件末段起点_ms=r['全部恢复条件末段起点_ms']))
    assert len(groups)==64 and len(comparisons)==4
    resolved=[]
    queue=[]
    short_count=0
    for key,group in groups.items():
        short=[r for r in group if r['全部恢复条件末段起点_ms'] is None]
        short_count+=len(short)
        representative=max(group,key=lambda item:(item['故障后观察_ms'],item['步长_ms']))
        r=representative
        if r['全部恢复条件末段起点_ms'] is not None:
            outcome='两秒内分位且终点满足' if r['分位_ms']<=2000 else '晚分位且终点满足'
        elif r['分位_ms'] is not None:
            outcome='已分位待核断流及恢复'
        elif r['跳令_ms'] is not None:
            outcome='已跳令待核分位及恢复'
        else:
            assert r['许可_ms'] is None
            outcome='观察窗内无欠压许可'
        resolved.append(dict(故障=key[0],位置=key[1],门组合=key[2],电阻_ohm=key[3],
            相关序号=' '.join(str(x['原表数据序号']) for x in group),
            短窗待证行数=len(short),采用序号=r['原表数据序号'],归并后=outcome))
        if r['全部恢复条件末段起点_ms'] is None:
            queue.append(dict(优先级=1 if outcome.startswith('已') else 2,故障=key[0],位置=key[1],门组合=key[2],
                 电阻_ohm=key[3],LF2退出=int(key[1]=='BC10'),LF2门_pu=.39 if key[2]=='偏差' else .40,
                 BC10门_pu=.38 if key[2]=='偏差' else .37,步长_ms=.5,故障时刻_s=.5,建议仿真终点_s=3.2,
                 原许可_ms=r['许可_ms'],原跳令_ms=r['跳令_ms'],原分位_ms=r['分位_ms'],
                 重点=outcome,原记录=r['原记录']))
    assert short_count==22 and len(queue)==12 and sum(r['优先级']==1 for r in queue)==4
    save('S7_78次录波复查.csv',detail)
    save('S7_短窗与长窗重叠核对.csv',comparisons)
    save('S7_64组物理条件.csv',resolved)
    save('S7_12组延长复验.csv',sorted(queue,key=lambda r:(r['优先级'],r['位置'],r['故障'],r['电阻_ohm'])))
    mains=[r for r in detail if r['位置']=='LF2']
    result=dict(native_new=0,read_runs=len(detail),physical_conditions=len(groups),short_unclear=short_count,
        affected_conditions=sum(r['短窗待证行数']>0 for r in resolved),extended=len(comparisons),needs_retest=len(queue),
        outcomes=Counter(r['归并后'] for r in resolved),
        max_gate_span_ms=max(r['同次BC10综合条件最长_ms'] for r in mains),main_runs=len(mains),
        pmax_warnings=sum(r['Pmax提示次数'] for r in detail),initialization_warnings=len(detail),
        sim_lost_supply=sum(r['仿真未供电提示次数'] for r in detail),source_index_sha256=sha(INDEX))
    (HERE/'summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(result,comparisons)

if __name__=='__main__':
    if not __debug__: raise RuntimeError('Run without -O.')
    main()
