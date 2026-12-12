"""Independently audit a completed TR4 native batch without starting PowerFactory."""
import argparse
import csv
import hashlib
import json
import math
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path


YEARS = ('Y0001', 'Y0010')
MODES = {
    'NONE': 'T4-M19',
    'OUT_LINE_STATION_I': 'T4-M19',
    'OUT_LINE_STATION_II': 'T4-M19',
    'OUT_TR_MAIN_I': 'T4-M22',
    'OUT_TR_MAIN_II': 'T4-M22',
    'BUSFAULT_BUS_NEW_35_I': 'T4-M19',
    'BUSFAULT_BUS_NEW_35_II': 'T4-M19',
    'BUSFAULT_BUS_LOAD_35_I': 'T4-M23',
    'BUSFAULT_BUS_LOAD_35_II': 'T4-M22',
    'BUSFAULT_BUS_LOAD_10_I': 'T4-M19',
    'BUSFAULT_BUS_LOAD_10_II': 'T4-M19',
}
TOL = 1e-6
COUNTS = (
    'above_22p5', 'above_22p45', 'above_22p448', 'reverse', 'lost',
    'above_nameplate', 'above_emergency_or_line_rating', 'voltage_out',
    'reactive_absorption_excess', 'bess_above_apparent_rating',
)
EXTREMA = {
    'peak_import': ('pcc_p_mw', max),
    'minimum_pcc': ('pcc_p_mw', min),
    'minimum_main_voltage': ('min_main_pu', min),
    'maximum_main_voltage': ('max_main_pu', max),
    'maximum_branch_loading': ('max_branch_load_pct', max),
    'maximum_unsupplied_load': ('unsupplied_load_mw', max),
}
REGRESSION_FIELDS = ('pcc_p_mw', 'pcc_q_mvar', 'min_main_pu', 'max_main_pu')


def require(condition, *detail):
    if not condition:
        raise ValueError(' '.join(map(str, detail)))


def load(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def rows(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        yield from csv.DictReader(stream)


def finite(row, field):
    value = float(row[field])
    require(math.isfinite(value), 'nonfinite', field, row['series'], row['hour'])
    return value


def pcc_id(event):
    return 'GRID_35_NEW' if event == 'BUSFAULT_BUS_LOAD_35_I' else 'GRID_35_MINE'


def check_file(path, record, year, event, start, stop, timestamps, schedule=None):
    require(sha256(path) == record['sha256'], 'SHA-256 mismatch', path)
    require(record['points'] == stop - start, 'manifest point count', path)
    points = 0
    counts = Counter({key: 0 for key in COUNTS})
    extrema = {}
    for hour, row in enumerate(rows(path), start):
        require(hour < stop and int(row['hour']) == hour, 'missing or extra hour', path, hour)
        require((row['series'], row['event'], row['mode'], row['pcc_ids']) ==
                (year, event, MODES[event], pcc_id(event)), 'case or PCC mismatch', path, hour)
        require(row['timestamp'] == timestamps[hour], 'timestamp mismatch', path, hour)
        require(row['native_valid'] == row['topology_allowed'] == '1', 'invalid native point', path, hour)
        if schedule is not None and event == 'NONE':
            scheduled = schedule[hour]
            for native_field, plan_field, tolerance in (
                ('source_pcc_mw', 'grid_MW', TOL),
                ('source_soc', 'SOC_end', 1e-8),
                ('bess_total_p_mw', 'bess_MW', .0005),
            ):
                require(abs(finite(row, native_field) - float(scheduled[plan_field])) < tolerance,
                        'B52 schedule reproduction', path, hour, native_field)
        point = {key: row[key] for key in ('event', 'mode', 'pcc_ids', 'timestamp')}
        point.update(year=year, hour=hour)
        for name, (field, choose) in EXTREMA.items():
            value = finite(row, field)
            if name not in extrema or choose(value, extrema[name]['value']) != extrema[name]['value']:
                extrema[name] = dict(point, value=value)
                if name == 'maximum_branch_loading':
                    branch = row.get('worst_branch') or next((field[:-9] for field, entry in row.items()
                        if field.endswith('_load_pct') and field != 'max_branch_load_pct' and entry and float(entry) == value), None)
                    if branch:
                        extrema[name]['branch'] = branch
        power = finite(row, 'pcc_p_mw')
        finite(row, 'pcc_q_mvar')
        counts.update({
            'above_22p5': power > 22.5 + TOL,
            'above_22p45': power > 22.45 + TOL,
            'above_22p448': power > 22.448 + TOL,
            'reverse': power < -.001,
            'lost': finite(row, 'unsupplied_load_mw') > 1e-5,
            'above_nameplate': int(row['branches_above_nameplate']) > 0,
            'above_emergency_or_line_rating': int(row['overloaded_branches']) > 0,
            'voltage_out': int(row['low_main_count']) + int(row['high_main_count']) > 0,
            'reactive_absorption_excess': row['pcc_absorption_excess'] == 'True',
            'bess_above_apparent_rating': int(row['bess_over_s_count']) > 0,
        })
        points += 1
    require(points == stop - start, 'CSV point count', path, points)
    for name in ('above_22p5', 'reverse', 'lost', 'above_nameplate', 'voltage_out'):
        require(counts[name] == record[name], 'report count mismatch', path, name)
    require(extrema['peak_import']['value'] == record['pcc_peak_mw'] and
            extrema['peak_import']['hour'] == int(record['peak_hour']), 'report peak mismatch', path)
    require(record['pcc'] == pcc_id(event), 'report PCC mismatch', path)
    require(record['method'] == ('ComLdf' if event == 'NONE' else 'ComStatsim'), 'report method mismatch', path)
    result = dict(points=points, counts=dict(counts), extrema=extrema, file=path.name, sha256=record['sha256'])
    if event != 'NONE':
        log = load(path.with_suffix('.json'))
        require((log['series'], log['event'], log['first'], log['last'], log['outputs']) ==
                (year, event, start, stop - 1, path.name), 'ComStatsim diagnostics key', path)
        require(log['code'] == log['n_errors'] == 0 and log['n_native_rows'] == points,
                'ComStatsim diagnostics validity', path)
        require(log['n_warnings'] == record['warnings'], 'ComStatsim warning total', path)
        result['qds_warning_messages'] = log['n_warnings']
        result['qds_warning_examples'] = log['warnings']
    else:
        result['ldf_diagnostics'] = ldf_diagnostics(path.with_suffix('.issues.jsonl'), year, stop, timestamps)
    return result


def regression(project, path):
    reference = project / 'outputs/tr4_full_closure_20261211/step5/base_Y0010.csv'
    expected = '2739cccd7ca571b056d2aea13a438ea647198e5b67c2cb05a6012fb43111ece8'
    require(sha256(reference) == expected, 'pilot reference hash', reference)
    maxima = {field: 0.0 for field in REGRESSION_FIELDS}
    compared = 0
    for actual, original in zip(rows(path), rows(reference)):
        if compared == 342:
            break
        require((actual['hour'], actual['timestamp']) == (original['hour'], original['timestamp']),
                'pilot regression time key', actual['hour'])
        for field in REGRESSION_FIELDS:
            difference = abs(finite(actual, field) - finite(original, field))
            maxima[field] = max(maxima[field], difference)
        compared += 1
    require(compared == 342 and max(maxima.values()) <= 1e-4, 'pilot regression', maxima)
    return dict(points=compared, max_absolute_differences=maxima, tolerance=1e-4)


def ldf_diagnostics(path, year, stop, timestamps):
    warning_messages = Counter()
    stages = Counter()
    years_hours = set()
    error_records = invalid_records = 0
    with path.open(encoding='utf-8-sig') as stream:
        for line in stream:
            row = json.loads(line)
            hour = int(row['hour'])
            require(row['series'] == year and row['event'] == 'NONE' and 0 <= hour < stop and
                    row['timestamp'] == timestamps[hour], 'ComLdf diagnostics key', path, hour)
            if row['warnings']:
                years_hours.add(hour)
                warning_messages.update(row['warnings'])
                stages[row['stage']] += 1
            error_records += bool(row['errors'])
            invalid_records += row['rc'] != 0 or not row['valid']
    return dict(warning_messages=sum(warning_messages.values()), warning_hours=len(years_hours),
                warning_records=sum(stages.values()), error_records=error_records, invalid_records=invalid_records,
                warning_stages=dict(stages), top_warning_messages=warning_messages.most_common(5))


def summarize(parts):
    counts = Counter()
    for part in parts:
        counts.update(part['counts'])
    extrema = {name: choose((part['extrema'][name] for part in parts), key=lambda p: p['value'])
               for name, (_, choose) in EXTREMA.items()}
    peak = extrema['peak_import']['value']
    return dict(points=sum(part['points'] for part in parts), counts=dict(counts), extrema=extrema,
                minimum_import_headroom_kw=(22.5 - peak) * 1000,
                import_limit_screen_pass=counts['above_22p5'] == 0,
                reserve_50kw_screen_pass=counts['above_22p45'] == 0,
                qds_warning_messages=sum(part.get('qds_warning_messages', 0) for part in parts),
                qds_chunks_with_warnings=sum(part.get('qds_chunks_with_warnings', part.get('qds_warning_messages', 0) > 0)
                                             for part in parts),
                ldf_issue_totals={
                    key: sum(part.get('ldf_issue_totals', part.get('ldf_diagnostics', {})).get(key, 0) for part in parts)
                    for key in ('warning_messages', 'warning_hours', 'warning_records', 'error_records', 'invalid_records')
                })


def b52_estimate(project):
    ref = project / 'outputs/tr4_finish_20261212/acn1/annual_by_event.csv'
    records = [row for row in rows(ref) if row['plan'] == 'B52']
    require({(row['year'], row['event']) for row in records} ==
            {(year, event) for year in YEARS for event in MODES if event != 'NONE'}, 'V0.4 estimate scope')
    peak = max(records, key=lambda row: float(row['max_mw']))
    return dict(file=str(ref), sha256=sha256(ref), points=sum(int(row['points']) for row in records),
                recomputed_points=sum(int(row['replaced']) for row in records),
                reused_archive_points=sum(int(row['untouched_native']) for row in records),
                max_mw=float(peak['max_mw']), peak_year=peak['year'], peak_event=peak['event'],
                peak_hour=int(peak['peak_hour']), minimum_import_headroom_kw=float(peak['min_margin_kw']),
                reverse=sum(int(row['reverse']) for row in records))


def audit(batch, project, partial):
    completed = load(batch / 'completed.json') if (batch / 'completed.json').is_file() else None
    input_check = load(batch / 'input_check.json')
    buffer = input_check.get('buffer_kw')
    scenario = 'SHIFT' if buffer else 'B'
    if completed:
        require(completed['status'] == 'execution_complete' and completed.get('buffer_kw') == buffer,
                'batch completion state', batch)
        mode = completed['mode']
    else:
        require(partial and buffer, 'missing completed.json (use --partial for a running SHIFT batch)', batch)
        mode = 'all'
    require(mode in ('pilot', 'all') and (mode == 'pilot' or buffer in (50, 52)), 'unsupported batch scope', mode)

    schedules = {}
    if buffer == 52:
        plan_path = project / 'outputs/tr4_finish_20261212/05_B52逐时调度.csv'
        expected = '119c5989459f41a37eba4ac6a384f9bebbbf3ec0a8e2a373f1dfe6ef68b6a769'
        require(sha256(plan_path) == expected, 'B52 source hash', plan_path)
        plans = list(rows(plan_path))
        schedules = {year: [row for row in plans if row['year'] == year] for year in YEARS}
        require(len(plans) == 2 * 8760 and all(len(plan) == 8760 for plan in schedules.values()), 'B52 plan year coverage')
        start = {year: datetime.fromisoformat(plan[0]['timestamp']) for year, plan in schedules.items()}
    else:
        start = {year: datetime(2026, 1, 1) for year in YEARS}
    timestamps = {year: [(start[year] + timedelta(hours=h)).isoformat(sep=' ', timespec='minutes')
                         for h in range(8760)] for year in YEARS}
    for year, plan in schedules.items():
        require(all(int(row['hour']) == hour and row['timestamp'] == timestamps[year][hour]
                    for hour, row in enumerate(plan)), 'B52 input time series', year)

    jobs = [('pilot', 'Y0010', 'pilot')]
    if mode == 'all':
        jobs += [(f'SHIFT-{year}-{kind}', year, kind) for year in ('Y0010', 'Y0001') for kind in ('base', 'n1')]
    if completed:
        require(completed['completed'] == [job for job, _, _ in jobs], 'completed job order', batch)
        require(completed['production_points'] == (192720 if mode == 'all' else 0), 'batch production count', batch)
    pilot = None
    annual = []
    checked_jobs = []
    for job, year, kind in jobs:
        folder = batch / job
        if not completed and not (folder / 'exit.json').is_file():
            break
        exit_info = load(folder / 'exit.json')
        require(exit_info['exit_code'] == 0 and not exit_info['issue'] and exit_info['phase']['stage'] == 'finished',
                'native worker incomplete', job)
        series = folder / 'series'
        report = load(series / 'report.json')
        require((report['status'], report['scenario'], report.get('buffer_kw'), report['kind']) ==
                ('completed', scenario, buffer, kind), 'series report identity', job)
        inputs = load(series / 'inputs.json')
        require(inputs['source'] == input_check['digests'] and inputs.get('buffer_kw') == buffer,
                'input digest mismatch across batch', job)
        records = {record['file']: record for record in report['outputs']}
        require(len(records) == len(report['outputs']), 'duplicate result file', job)
        groups = {}
        for event in MODES:
            if (kind == 'n1') == (event == 'NONE'):
                continue
            if kind == 'n1':
                spans = [(first, first + 2190, f'_{first:04}_{first + 2189:04}') for first in range(0, 8760, 2190)]
            else:
                spans = [(0, 355 if kind == 'pilot' else 8760, '')]
            parts = []
            for first, stop, suffix in spans:
                name = f'{scenario}_{year}_{event}{suffix}.csv'
                require(name in records, 'missing expected result file', job, name)
                parts.append(check_file(series / name, records.pop(name), year, event, first, stop,
                                        timestamps[year], schedules.get(year)))
            groups[event] = dict(summarize(parts), year=year, event=event, mode=MODES[event],
                                 pcc=pcc_id(event), result_files=parts)
        require(not records and sum(row['points'] for row in groups.values()) == report['points'],
                'unexpected result files or point count', job)
        if kind == 'pilot':
            pilot = groups['NONE']
            pilot['baseline_regression'] = regression(project, series / pilot['result_files'][0]['file'])
        else:
            annual.extend(groups.values())
        checked_jobs.append(job)

    result = dict(batch=str(batch), mode=mode, buffer_kw=buffer, execution_complete=bool(completed),
                  checked_jobs=checked_jobs, pilot=pilot, annual_points=sum(row['points'] for row in annual),
                  annual_by_year_event=annual, annual_groups={},)
    for scope in ('normal', 'n1'):
        eligible = [row for row in annual if (row['event'] == 'NONE') == (scope == 'normal')]
        if eligible:
            result['annual_groups'][scope] = {
                'all': summarize(eligible),
                'by_year': {year: summarize([row for row in eligible if row['year'] == year])
                            for year in YEARS if any(row['year'] == year for row in eligible)},
                'by_pcc': {pcc: summarize([row for row in eligible if row['pcc'] == pcc])
                           for pcc in sorted({row['pcc'] for row in eligible})},
            }
    if buffer == 52:
        estimate = b52_estimate(project)
        actual_n1 = result['annual_groups'].get('n1', {}).get('all')
        if actual_n1 and actual_n1['points'] == estimate['points']:
            estimate['native_minus_estimate_headroom_kw'] = (
                actual_n1['minimum_import_headroom_kw'] - estimate['minimum_import_headroom_kw'])
            estimate['native_minus_estimate_reverse_points'] = actual_n1['counts']['reverse'] - estimate['reverse']
        result['v04_b52_n1_estimate'] = estimate
    result['scope_notes'] = [
        'PCC screens use the one connected terminal measured after each event. Both terminals use the same provisional study threshold.',
        'Import screens use 1e-6 MW tolerance. Reverse means P < -0.001 MW. Outage samples are mutually exclusive study cases.',
        'Nameplate loading means any reported line or transformer above 100%. The runner stores a separate emergency loading count.',
        'QDS warning messages come from chunk diagnostics. Their counts cannot be allocated to hours. ComLdf diagnostics report per-call messages and distinct hours.',
        'ComStatsim CSVs contain no realized battery SOC, so annual contingency energy and continuous service are outside these results.',
    ]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('batch', type=Path)
    parser.add_argument('--project-root', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--output', type=Path)
    parser.add_argument('--partial', action='store_true', help='Audit only workers already finished in a running SHIFT batch')
    args = parser.parse_args()
    result = audit(args.batch.resolve(), args.project_root.resolve(), args.partial)
    rendered = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    if args.output:
        args.output.write_text(rendered, encoding='utf-8')
    else:
        print(rendered, end='')


if __name__ == '__main__':
    main()
