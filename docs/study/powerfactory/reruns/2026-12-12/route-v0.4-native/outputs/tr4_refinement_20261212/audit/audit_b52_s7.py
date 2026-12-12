"""Recheck the B52 annual series and merge S7's 12 extended recordings into the 64 conditions."""

import argparse
from collections import Counter, defaultdict
import csv
import gzip
from hashlib import sha256
import json
import math
from pathlib import Path


OUTPUTS = Path(__file__).resolve().parents[2]
NATIVE = OUTPUTS / 'tr4_native_rerun_20261212'
BASELINE = OUTPUTS / 'tr4_finish_20261212'
PCC_LIMIT_MW = 22.5
FAULT_TIME_S = .5
LIMIT_A = 11000 / math.sqrt(3) / 10.5


def require(condition, context):
    if not condition:
        raise ValueError(context)


def load(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def csv_rows(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        yield from csv.DictReader(stream)


def save_csv(path, rows):
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def pcc_summary(groups):
    peak = max(groups, key=lambda g: g['peak_p_mw'])
    return dict(points=sum(g['points'] for g in groups),
                reserve_below_50=sum(g['reserve_below_50'] for g in groups),
                reserve_50_to_52=sum(g['reserve_50_to_52'] for g in groups),
                min_headroom_kw=peak['min_headroom_kw'], peak_p_mw=peak['peak_p_mw'],
                peak_year=peak['year'], peak_hour=peak['peak_hour'], peak_timestamp=peak['peak_timestamp'],
                peak_event=peak['event'], peak_pcc=peak['pcc'],
                reverse=sum(g['reverse'] for g in groups),
                above_nameplate=sum(g['above_nameplate'] for g in groups),
                lost_load=sum(g['lost_load'] for g in groups))


def audit_pcc(out):
    batch = NATIVE / 'step5/B52_annual'
    completed = load(batch / 'completed.json')
    require(completed['production_points'] == 192720 and completed['buffer_kw'] == 52, 'B52 scope')
    near, groups = [], []
    for job in completed['completed']:
        if job == 'pilot':
            continue
        series = batch / job / 'series'
        _, year, kind = job.split('-')
        report = load(series / 'report.json')
        require(report['kind'] == kind and report['buffer_kw'] == 52, job)
        event_data = defaultdict(list)
        for rec in report['outputs']:
            path = series / rec['file']
            require(digest(path) == rec['sha256'], f'CSV fingerprint {path}')
            data = list(csv_rows(path))
            require(len(data) == rec['points'], f'CSV size {path}')
            event_data[data[0]['event']].extend(data)
        require(len(event_data) == (1 if kind == 'base' else 10), f'event coverage {job}')
        for event, data in event_data.items():
            pcc = 'GRID_35_NEW' if event == 'BUSFAULT_BUS_LOAD_35_I' else 'GRID_35_MINE'
            require(len(data) == 8760 and all(int(r['hour']) == h and r['event'] == event and r['pcc_ids'] == pcc
                    and r['series'] == year and r['native_valid'] == '1' for h, r in enumerate(data)),
                    f'mapped series {year} {event}')
            peak = max(data, key=lambda row: float(row['pcc_p_mw']))
            counts = Counter()
            for row in data:
                measured = float(row['pcc_p_mw'])
                margin = 1000 * (PCC_LIMIT_MW - measured)
                require(math.isfinite(margin), f'missing power {year} {event} {row["hour"]}')
                counts['reserve_below_50'] += margin < 50
                counts['reserve_50_to_52'] += 50 < margin < 52
                counts['reverse'] += measured < -.001
                counts['above_nameplate'] += int(row['branches_above_nameplate']) > 0
                counts['lost_load'] += float(row['unsupplied_load_mw']) > 1e-5
                if margin < 52:
                    near.append(dict(year=year, event=event, pcc=pcc, mode=row['mode'], hour=int(row['hour']),
                                     timestamp=row['timestamp'], pcc_p_mw=measured, headroom_kw=margin,
                                     worst_branch=row.get('worst_branch'),
                                     max_branch_load_pct=row['max_branch_load_pct'],
                                     unsupplied_load_mw=row['unsupplied_load_mw']))
            groups.append(dict(year=year, event=event, pcc=pcc, points=len(data), peak_hour=int(peak['hour']),
                               peak_timestamp=peak['timestamp'], peak_p_mw=float(peak['pcc_p_mw']),
                               min_headroom_kw=1000 * (PCC_LIMIT_MW - float(peak['pcc_p_mw'])), **counts))
    groups.sort(key=lambda row: (row['year'], row['event']))
    near.sort(key=lambda row: (row['headroom_kw'], row['year'], row['event']))
    require(len(groups) == 22 and sum(g['points'] for g in groups) == 192720, 'B52 count')
    normal = [g for g in groups if g['event'] == 'NONE']
    n1 = [g for g in groups if g['event'] != 'NONE']
    result = dict(normal=pcc_summary(normal), n1=pcc_summary(n1),
                  n1_by_pcc={pcc: pcc_summary([g for g in n1 if g['pcc'] == pcc])
                             for pcc in ('GRID_35_MINE', 'GRID_35_NEW')},
                  n1_by_year_pcc={year: {pcc: pcc_summary([g for g in n1 if g['year'] == year and g['pcc'] == pcc])
                                        for pcc in ('GRID_35_MINE', 'GRID_35_NEW')}
                                  for year in ('Y0001', 'Y0010')},
                  below_52_distinct_year_hours=len({(r['year'], r['hour']) for r in near}),
                  below_52_by_year_event=[dict(year=year, event=event, points=count) for (year, event), count in
                                         sorted(Counter((r['year'], r['event']) for r in near).items())],
                  below_52_headroom_range_kw=[near[0]['headroom_kw'], near[-1]['headroom_kw']])
    tightest = [row for row in near if row['headroom_kw'] == near[0]['headroom_kw']]
    result['identical_minimum_by_year'] = dict(Counter(row['year'] for row in tightest))
    result['below_52_distinct_hours_by_year'] = {
        year: len({row['hour'] for row in near if row['year'] == year}) for year in ('Y0001', 'Y0010')}
    ref = load(NATIVE / 'step5/annual_audit.json')
    require(result['n1']['min_headroom_kw'] == ref['annual_groups']['n1']['all']['minimum_import_headroom_kw'],
            'independent PCC cross-check')
    result['v04_estimated_n1_min_headroom_kw'] = ref['v04_b52_n1_estimate']['minimum_import_headroom_kw']
    result['native_minus_v04_kw'] = (result['n1']['min_headroom_kw'] - result['v04_estimated_n1_min_headroom_kw'])
    save_csv(out / 'B52_分年分事故进口与安全筛查.csv', groups)
    save_csv(out / 'B52_余量小于52kW的原生点.csv', near)
    return result


def s7_key(row):
    return row['故障'], row['位置'], row['门组合'], float(row['电阻_ohm'])


def opt_float(value):
    return float(value) if value != '' else None


def extract_trace(trace, device):
    opened = sent = permit_time = recovered = residual = active_since = None
    recorded_ms = peak_a = longest_overlap = 0.0
    with gzip.open(trace, 'rt', encoding='utf-8', newline='') as stream:
        for row in csv.DictReader(stream):
            t = (float(row['time_s']) - FAULT_TIME_S) * 1000
            if t < -1e-6:
                continue
            require(t >= recorded_ms - 1e-6, f'nonmonotonic time {trace}')
            recorded_ms = t
            if opened is None:
                peak_a = max(peak_a, 1000 * max(abs(float(row['ES2_I' + phase])) for phase in 'ABC'))
                if float(row[device + '_closed']) < .5:
                    opened = t
            if sent is None and float(row[device + '_trip']) > .5:
                sent = t
            permit = float(row[device + '_permit']) > .5
            if permit and permit_time is None:
                permit_time = t
            picked_up = device == 'BC10' and permit and float(row['BC10_oc']) > .5 and any(
                float(row['BC10_fwd_' + phase]) > .5 for phase in 'ABC')
            if picked_up:
                if active_since is None:
                    active_since = t
                longest_overlap = max(longest_overlap, t - active_since)
            else:
                active_since = None
            require(float(row['PCS_trip']) <= .5, f'PCS tripped {trace}')
            low_residual = opened is not None and float(row['U_F2']) < .05
            residual = (t if residual is None else residual) if low_residual else None
            if not low_residual or t < opened + 25 - 1e-6:
                recovered = None
                continue
            i_max = 1000 * max(abs(float(row[device + '_I' + phase])) for phase in 'ABC')
            u2 = float(row['U_L2'])
            good = (i_max < .01 and .90 <= float(row['U_L1']) <= 1.10 and float(row['Motor1_speed']) >= .90
                    and (u2 >= .90 if device == 'LF2' else u2 < .05))
            recovered = (t if recovered is None else recovered) if good else None
    return dict(observe_ms=recorded_ms, permit_ms=permit_time, trip_ms=sent, open_ms=opened,
                sustained_f2_residual_ms=residual, recovery_ms=recovered, peak_a=peak_a,
                max_combined_pickup_ms=longest_overlap if device == 'BC10' else None)


def check_s7_trace(summary, root):
    case = root / summary['path']
    log_path, = case.glob('*.json')
    log = load(log_path)
    trace = case / log['trace']
    channel_stats = extract_trace(trace, summary['expected'])
    require(log['qualified_calc'] and log['category'] == summary['category'], f'invalid S7 case {case}')
    require(set(log['opens_s']) <= {summary['expected']} and set(log['trips_s']) <= {summary['expected']},
            f'unexpected S7 trip or opening {case}')
    require(log['dt_s'] == .0005 and log['fault_readback']['time_s'] == FAULT_TIME_S
            and log['fault_readback']['R_f'] == summary['resistance_ohm']
            and log['fault_readback']['target'] == 'F2', f'S7 fault readback {case}')
    require(not log['numerical_warnings'] and all(c['rc'] == 0 and not c['errors'] for c in log['commands']),
            f'S7 numerical execution {case}')
    require(summary['overlap_max_absolute_channel_delta'] == 0 and summary['archive_end_since_fault_s'] == 1.9,
            f'S7 matching prefix {case}')
    for field, key in (('observe_ms', 'observed_end_since_fault_s'), ('permit_ms', 'first_permission_s'),
                       ('sustained_f2_residual_ms', 'sustained_residual_lt_0p05_s'),
                       ('recovery_ms', 'sustained_recovery_s')):
        actual, expected = channel_stats[field], summary[key]
        require((actual is None and expected is None) or (actual is not None and expected is not None
                and math.isclose(actual, 1000 * expected, abs_tol=1e-6)), f'S7 {field} {case}')
    for field, mapping in (('trip_ms', 'trips_s'), ('open_ms', 'opens_s')):
        recorded = log[mapping].get(summary['expected'])
        require(recorded is None and channel_stats[field] is None or recorded is not None and
                channel_stats[field] is not None and math.isclose(channel_stats[field], recorded * 1000, abs_tol=1e-6),
                f'S7 {field} {case}')
    require(channel_stats['peak_a'] < LIMIT_A and math.isclose(channel_stats['peak_a'], log['ESS2_faulted_peak_A'],
                abs_tol=1e-6), f'S7 current limit {case}')
    return dict(**channel_stats, source_log=log_path.relative_to(OUTPUTS).as_posix(), trace_sha256=digest(trace),
                warning_pmax=sum('Pmax' in w and '0.08 MW' in w for c in log['commands'] for w in c['warnings']),
                warning_init=sum('在平衡潮流下进行不平衡仿真的初始化' in w for c in log['commands'] for w in c['warnings']))


def outcome(row):
    opened, recovery = row['open_ms'], row['recovery_ms']
    if opened is None:
        return '未分位_已出现欠压许可' if row['permit_ms'] is not None else '未分位_未出现欠压许可'
    if recovery is None:
        return '已分位_窗口内未证实恢复'
    if opened > 2000:
        return '晚于2s分位_窗口内恢复'
    if recovery > 2000:
        return '2s内分位_晚于2s恢复'
    return '2s内分位及恢复'


def audit_s7(out):
    old_root = BASELINE / 's7'
    new_root = NATIVE / 's7/results'
    physical = {s7_key(r): r for r in csv_rows(old_root / 'S7_64组物理条件.csv')}
    old_time = {r['原表数据序号']: r for r in csv_rows(old_root / 'S7_78次录波复查.csv')}
    needed = {r['原记录']: s7_key(r) for r in csv_rows(old_root / 'S7_12组延长复验.csv')}
    new_report = load(new_root / 'summary.json')
    require(len(physical) == 64 and len(old_time) == 78 and len(needed) == 12 and new_report['completed_count'] == 12,
            'S7 scope')
    updated = {}
    for summary in new_report['cases']:
        fault, side = summary['input_case'].split('_')
        gates = '名义' if summary['gates_pu'] == [.4, .37] else '偏差'
        key = (fault, summary['expected'], gates, summary['resistance_ohm'])
        require(needed[summary['reference_log']] == key and {'main': 'LF2', 'backup': 'BC10'}[side] == key[1]
                and key not in updated, f'S7 overlap key {key}')
        updated[key] = check_s7_trace(summary, new_root)
    evidence = []
    for key, row in physical.items():
        old = old_time[row['采用序号']]
        require(s7_key(old) == key, f'S7 prior representative {key}')
        baseline = row['归并后']
        if key in updated:
            chosen = updated[key]
        else:
            chosen = dict(observe_ms=float(old['故障后观察_ms']), permit_ms=opt_float(old['许可_ms']),
                          trip_ms=opt_float(old['跳令_ms']), open_ms=opt_float(old['分位_ms']),
                          sustained_f2_residual_ms=opt_float(old['F2持续低于0点05_ms']),
                          recovery_ms=opt_float(old['全部恢复条件末段起点_ms']), peak_a=opt_float(old['峰值_A']),
                          max_combined_pickup_ms=None, source_log=old['原记录'], trace_sha256=old['录波SHA256'],
                          warning_pmax=int(old['Pmax提示次数']), warning_init=int(old['平衡初始化提示次数']))
        evidence.append(dict(fault=key[0], relay=key[1], undervoltage_gates=key[2], resistance_ohm=key[3],
                             observed_step_ms=.5 if key in updated else float(old['步长_ms']),
                             is_new_long_window=key in updated, prior_class=baseline,
                             prior_observe_ms=float(old['故障后观察_ms']), final_class=outcome(chosen), **chosen))
    reopened = [row for row in evidence if row['is_new_long_window']]
    require(len(reopened) == 12 and all(abs(row['observe_ms'] - 2700) < 1e-5 for row in reopened), 'S7 terminal windows')
    counts = Counter(row['final_class'] for row in evidence)
    result = dict(physical_combinations=len(evidence), new_long_runs=len(reopened), classification=dict(counts),
                  new_classification=dict(Counter(row['final_class'] for row in reopened)),
                  by_observation_end_ms=dict(Counter(round(row['observe_ms']) for row in evidence)),
                  window_end_by_class=[dict(observe_ms=observe_ms, classification=label, count=count)
                                       for (observe_ms, label), count in sorted(Counter(
                                           (round(row['observe_ms']), row['final_class']) for row in evidence).items())],
                  all_detected_within_2s=sum(row['open_ms'] is not None and row['open_ms'] <= 2000 for row in evidence),
                  recovered_by_window_end=sum(row['recovery_ms'] is not None for row in evidence),
                  new_peak_a=max(row['peak_a'] for row in reopened), limit_a=LIMIT_A,
                  new_warning_pmax=sum(row['warning_pmax'] for row in reopened),
                  new_warning_init=sum(row['warning_init'] for row in reopened))
    save_csv(out / 'S7_64组更新分类与观察时长.csv', evidence)
    save_csv(out / 'S7_12组原生长窗指标.csv', reopened)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, default=Path(__file__).resolve().parent)
    out = parser.parse_args().out
    out.mkdir(parents=True, exist_ok=True)
    result = dict(b52=audit_pcc(out), s7=audit_s7(out))
    (out / 'summary.json').write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n',
                                     encoding='utf-8')


if __name__ == '__main__':
    main()
