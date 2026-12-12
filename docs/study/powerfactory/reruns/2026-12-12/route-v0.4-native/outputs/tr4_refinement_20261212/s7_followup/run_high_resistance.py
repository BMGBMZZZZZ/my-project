"""Extend two nominal-gate S7 F2 backup cases to 3.2 seconds after fault onset."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import runpy
import shutil
import struct
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
NATIVE = HERE.parents[1] / 'tr4_native_rerun_20261212' / 's7'
SELECTED = {('LL_backup', 16.0), ('LLG_backup', 8.0)}
ABSOLUTE_STOP_S = 3.7


def selected_cases(runner):
    candidates = [case for case in runner['archive_cases']() if (case['case'], case['resistance']) in SELECTED]
    previous = NATIVE / 'results'
    original_digest = runner['PACKAGE_SHA256']
    source_summary = json.loads((previous / 'summary.json').read_text(encoding='utf-8-sig'))
    if source_summary['source_sha256'] != original_digest or len(candidates) != len(SELECTED):
        raise RuntimeError('Frozen source or selected case mismatch')
    for case in candidates:
        match, = [old for old in source_summary['cases'] if old['reference_log'] == case['old_log']]
        previous_log, = (previous / match['path']).glob('*.json')
        report = json.loads(previous_log.read_text(encoding='utf-8-sig'))
        if not (case['lf'] == .4 and case['bc'] == .37 and case['dt'] == .0005 and case['expected'] == 'BC10'
                and match['first_permission_s'] is not None and report['category'] == 'no_clear'
                and report['qualified_calc'] and math.isclose(report['last_s'], 3.2, abs_tol=1e-6)):
            raise RuntimeError(f'Unexpected prior evidence {previous_log}')
        previous_trace = previous_log.parent / report['trace']
        if not previous_trace.is_file():
            raise RuntimeError(f'Missing prior waveform {previous_trace}')
        case.update(old_wave=previous_trace, old_log=previous_log.relative_to(HERE.parents[1]).as_posix(),
                    stop=ABSOLUTE_STOP_S)
    return candidates


def ensure_free_seat():
    for args in (['/fi', 'imagename eq PowerFactory.exe'], ['/m', 'powerfactory.pyd'], ['/m', 'digapi.dll']):
        found = subprocess.run(['tasklist.exe', *args, '/fo', 'csv', '/nh'], capture_output=True, check=True, timeout=20)
        if any(line.lstrip().startswith(b'"') for line in found.stdout.splitlines()):
            raise RuntimeError('PowerFactory is already in use')


def snapshot(staged, output):
    files = [path for path in staged.glob('*') if path.suffix == '.json']
    files.extend(path for path in staged.glob('[0-9][0-9]_*/*') if path.is_file())
    output.mkdir(parents=True, exist_ok=False)
    fingerprints = {}
    for path in sorted(files):
        relative = path.relative_to(staged)
        dest = output / relative
        dest.parent.mkdir(exist_ok=True)
        shutil.copyfile(path, dest)
        original_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        if hashlib.sha256(dest.read_bytes()).hexdigest() != original_hash:
            raise RuntimeError(f'Copied evidence checksum mismatch {dest}')
        fingerprints[relative.as_posix()] = original_hash
    (output / 'sha256.json').write_text(json.dumps(fingerprints, indent=2) + '\n', encoding='utf-8')


def execute_worker(runner, cases, staging):
    sys.path.insert(0, str(runner['REFERENCE']))
    import run_resistance as original

    run_point = original.run_point
    evidence = []

    def capture(app, pf, prepared, case, resistance, dt, output, stage, stop):
        inc, _, _, _, fault, expected, relays, _, _ = prepared
        mode = dict(case=case, project=app.GetActiveProject().loc_name, study_case=app.GetActiveStudyCase().loc_name,
                    iopt_sim=inc.iopt_sim, iopt_net=inc.iopt_net, iopt_adapt=inc.iopt_adapt,
                    expected=expected, deactivated_relays=sorted(name for name, r in relays.items() if r.outserv),
                    offered_source=[g.loc_name for g in app.GetCalcRelevantObjects('*.ElmGenstat')
                                    if not g.outserv and g.IsEnergized()],
                    fault_target=fault.p_target.loc_name, fault_time_s=fault.time)
        if (mode['iopt_sim'], mode['iopt_net'], mode['iopt_adapt'], mode['deactivated_relays']) != ('rms', 'unsym', 0, ['LF2']):
            raise RuntimeError(f'Unexpected frozen simulation mode {mode}')
        report = run_point(app, pf, prepared, case, resistance, dt, output, stage, stop)
        mode['integration_step_s'] = inc.dtgrd
        if not math.isclose(mode['integration_step_s'], .0005, abs_tol=1e-9):
            raise RuntimeError(f'PowerFactory step readback mismatch {mode}')
        evidence.append(mode)
        return report

    original.run_point = capture
    try:
        passed = runner['execute'](cases, staging)
    finally:
        (staging / 'mode_readback.json').write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return passed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='Inspect hashes, original cases and window without starting PF')
    parser.add_argument('--out', type=Path, help='Copy raw evidence into this new directory after running')
    parser.add_argument('--worker', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    runner = runpy.run_path(str(NATIVE / 'rerun_long_window.py'))
    cases = selected_cases(runner)
    if args.check:
        print(f'Validated {len(cases)} cases at dt=0.5 ms, stop={ABSOLUTE_STOP_S:.1f} s')
        return 0
    if sys.version_info[:2] != (3, 10) or struct.calcsize('P') != 8:
        parser.error('Use 64-bit Python 3.10')
    if args.out and args.out.exists():
        parser.error('Output directory already exists')
    local_temp = Path(os.environ['LOCALAPPDATA']) / 'Temp'
    if local_temp.resolve().drive.upper() != 'C:':
        parser.error('The independent PowerFactory library needs local C: temporary storage')
    if args.worker:
        staging = args.worker.resolve()
        if (args.out or staging.parent != local_temp.resolve() or not staging.name.startswith('TR4_s7_high_resistance_')
                or not staging.is_dir() or any(staging.iterdir())):
            parser.error('Invalid temporary worker directory')
        return 0 if execute_worker(runner, cases, staging) else 1
    ensure_free_seat()
    staging = Path(tempfile.mkdtemp(prefix='TR4_s7_high_resistance_', dir=local_temp))
    print(f'Local temporary workspace {staging}', flush=True)
    try:
        rc = subprocess.run([sys.executable, '-I', '-B', '-u', str(Path(__file__).resolve()), '--worker', str(staging)],
                            check=False).returncode
    finally:
        if args.out:
            snapshot(staging, args.out.resolve())
    ensure_free_seat()
    return rc


if __name__ == '__main__':
    sys.exit(main())
