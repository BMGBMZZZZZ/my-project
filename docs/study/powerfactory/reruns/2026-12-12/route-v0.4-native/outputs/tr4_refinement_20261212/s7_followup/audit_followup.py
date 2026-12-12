"""Verify long waveforms and publish the two changed rows of the prior S7 64-case audit."""

import argparse
from collections import Counter
import csv
import gzip
from hashlib import sha256
import json
import math
from pathlib import Path
import runpy


HERE = Path(__file__).resolve().parent


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def require(condition, description):
    if not condition:
        raise ValueError(description)


def same(left, right):
    return math.isclose(left, right, rel_tol=0, abs_tol=1e-6)


def switch_readback(trace):
    previous = None
    longest = 0.0
    rows = 0
    with gzip.open(trace, 'rt', encoding='utf-8', newline='') as stream:
        for row in csv.DictReader(stream):
            now = float(row['time_s'])
            if previous is not None:
                require(now >= previous - 1e-9, 'Recording times reverse')
                longest = max(longest, now - previous)
            require(float(row['LF2_closed']) >= .5, 'LF2 branch switch opened unexpectedly')
            if previous is None:
                require(float(row['BC10_closed']) >= .5, 'BC10 tie was not initially closed')
            previous = now
            rows += 1
    require(longest <= .00050001 and same(previous, 3.7), 'Maximum step or final recording time mismatch')
    return rows, longest, previous


def run_audit(source, output):
    functions = runpy.run_path(str(HERE.parent / 'audit/audit_b52_s7.py'))
    summary = read_json(source / 'summary.json')
    modes = {r['case']: r for r in read_json(source / 'mode_readback.json')}
    require(summary['completed_count'] == len(modes) == 2, 'Two native cases are required')
    for relative, expected in read_json(source / 'sha256.json').items():
        require(sha256((source / relative).read_bytes()).hexdigest() == expected, f'Evidence checksum {relative}')
    original_path = HERE.parent / 'audit/S7_64组更新分类与观察时长.csv'
    with original_path.open(encoding='utf-8-sig', newline='') as stream:
        baseline = list(csv.DictReader(stream))
    original_hash = sha256(original_path.read_bytes()).hexdigest()
    revised = []
    for item in summary['cases']:
        report_path, = (source / item['path']).glob('*.json')
        report = read_json(report_path)
        trace = report_path.parent / report['trace']
        mode = modes[item['input_case']]
        require((mode['iopt_sim'], mode['iopt_net'], mode['deactivated_relays'], mode['offered_source']) ==
                ('rms', 'unsym', ['LF2'], ['GFM_ESS2']), 'Different active configuration')
        require(report['qualified_calc'] and all(report['checks'].values()) and not report['numerical_warnings'],
                'Native solver or model criteria failed')
        require(item['reference_category'] == 'no_clear' and item['archive_end_since_fault_s'] == 2.7
                and item['overlap_max_absolute_channel_delta'] == 0, '2.7 s waveform prefix mismatch')
        row_count, max_step, absolute_end = switch_readback(trace)
        signals = functions['extract_trace'](trace, 'BC10')
        for observed, expected in (
            (signals['open_ms'], item['opens_s']['BC10'] * 1000),
            (signals['trip_ms'], item['trips_s']['BC10'] * 1000),
            (signals['recovery_ms'], item['sustained_recovery_s'] * 1000),
            (signals['peak_a'], item['ESS2_faulted_peak_A']),
        ):
            require(same(observed, expected), 'Waveform and native summary mismatch')
        event, = report['generated_events']
        timer = report['settings']['BC10']['timer_s'] * 1000
        delay = report['settings']['BC10']['breaker_delay_s'] * 1000
        require(event['target'] == 'BC10' and same((event['time_s'] - .5) * 1000, signals['trip_ms']),
                'Native BC10 switching event time')
        require(abs(signals['trip_ms'] - signals['permit_ms'] - timer) < 1 and
                same(signals['open_ms'] - signals['trip_ms'], delay), 'BC10 timer and contact delay')
        fault = item['input_case'].split('_')[0]
        old, = [r for r in baseline if (r['fault'], r['relay'], r['undervoltage_gates'], float(r['resistance_ohm'])) ==
                (fault, 'BC10', '名义', item['resistance_ohm'])]
        require(old['final_class'] == '未分位_已出现欠压许可' and float(old['observe_ms']) == 2700,
                'Different 64-case baseline row')
        absolute_event = report['fault_readback']['time_s']
        new_class = functions['outcome'](signals)
        require(same(absolute_event, .5) and same(absolute_end - absolute_event, 3.2)
                and new_class == '晚于2s分位_窗口内恢复', 'New classification')
        revised.append(dict(fault=fault, relay='BC10', resistance_ohm=item['resistance_ohm'],
                            old_class=old['final_class'], revised_class=new_class, old_window_s=2.7,
                            window_s=absolute_end - absolute_event, absolute_end_s=absolute_end, rows=row_count,
                            max_recorded_interval_ms=1000 * max_step, common_prefix_rows=item['overlap_rows'],
                            recorded_contact_delay_ms=signals['open_ms'] - signals['trip_ms'], **signals))
    counts = Counter(r['final_class'] for r in baseline)
    windows = Counter(str(round(float(r['observe_ms']))) for r in baseline)
    for row in revised:
        counts[row['old_class']] -= 1
        counts[row['revised_class']] += 1
        windows['2700'] -= 1
        windows['3200'] += 1
    require(len(baseline) == sum(counts.values()) == sum(windows.values()) == 64, 'The denominator stays at 64')
    output.mkdir(parents=True, exist_ok=True)
    functions['save_csv'](output / 'S7_两组分类修订.csv', revised)
    result = dict(physical_conditions=len(baseline), followup_runs=len(revised), original_table_sha256=original_hash,
                  updated_classification={category: count for category, count in counts.items() if count},
                  observed_windows_ms=dict(windows),
                  recovered_within_observed_window=sum(bool(r['recovery_ms']) for r in baseline) + len(revised),
                  cases=revised)
    (output / 'audit.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=HERE / 'results')
    parser.add_argument('--out', type=Path, default=HERE)
    args = parser.parse_args()
    run_audit(args.source, args.out)


if __name__ == '__main__':
    main()
