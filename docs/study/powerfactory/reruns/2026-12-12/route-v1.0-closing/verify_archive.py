"""Verify the TR4 closing package without PowerFactory or third-party modules."""
from __future__ import annotations

import csv
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MANIFEST = '文件清单.csv'

def rows(name):
    with (ROOT / name).open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))

def read_json(name):
    return json.loads((ROOT / name).read_text(encoding='utf-8-sig'))

def require(ok, message):
    if not ok:
        raise ValueError(message)

def files():
    entries = rows(MANIFEST)
    expected = {row['文件']: row for row in entries}
    require(len(entries) == len(expected), 'Duplicate file name in manifest')
    actual = {p.relative_to(ROOT).as_posix(): p for p in ROOT.rglob('*')
              if p.is_file() and '__pycache__' not in p.parts and p != ROOT / MANIFEST}
    require(actual.keys() == expected.keys(),
            f'Archive membership differs: {sorted(actual.keys() ^ expected.keys())}')
    for name, path in actual.items():
        row = expected[name]
        require(path.stat().st_size == int(row['字节']), f'Length mismatch: {name}')
        h = hashlib.sha256()
        with path.open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                h.update(chunk)
        require(h.hexdigest() == row['SHA256'], f'SHA-256 mismatch: {name}')
    return len(actual)

def check_w1():
    attempts = read_json('W1/native/attempts.json')
    records = rows('W1/PF_14组.csv')
    high = [r for r in records if r['组别'] == '高阻']
    metallic = [r for r in records if float(r['电阻_Ω']) == 0]
    require(len(attempts) == len(records) == len({r['folder'] for r in attempts}) == 14, 'W1 run count')
    require(all(r['state'] == 'finished' for r in attempts), 'W1 unfinished run')
    require(len(high) == 10 and len(metallic) == 4, 'W1 case scope')
    require(sum(not r['实际分位_s'] for r in high) == 6, 'W1 non-clearing count')
    late = [r for r in high if r['实际分位_s']]
    require(len(late) == 4 and all(float(r['实际分位_s']) > 2 and
            0 < float(r['首段负序许可_ms']) < 600 for r in late), 'W1 late contact or permission')
    require(all(float(r['实际分位_s']) < 2 and r['其余开关'] == '保持合位' for r in metallic),
            'W1 metallic contacts')
    for r in records:
        require((ROOT / 'W1' / r['原生录波']).is_file(), 'Missing raw waveform')

def check_w2():
    pts = read_json('W2/native_points.json')
    rs = rows('W2/原生逐点.csv')
    require(len(pts) == len(rs) == 8, 'W2 representative point count')
    scope = {(str(p['count']), p['feeder'], p['fault']) for p in pts}
    require(scope == {(n,f,k) for n in ('1','4') for f in ('GENERAL','IMPORTANT')
                      for k in ('LL','3PH')}, 'W2 point scope')
    for r in rs:
        p = pts[int(r['点号']) - 1]
        require((str(p['count']), p['feeder'], p['fault']) ==
                (r['储能台数'], r['馈线'], r['故障']), 'W2 point identity')
        if p['fault'] == 'LL':
            require(r['初始告警'] == '1' and not r['本馈线实际分位_s'], 'W2 two-phase boundary')
        else:
            require(r['分位后告警'] == '1' and r['本馈线实际分位_s'] in ('0.270','0.280'),
                    'W2 three-phase contact or warning')
    one, four = [read_json(f'W2/native_setup_{i}.json') for i in (1,4)]
    require(one['pfd'] == four['pfd'], 'W2 frozen PFD fingerprint')

def check_register():
    ev = rows('W4/归档证据行.csv')
    old = [r['原文'] for r in ev if r['编号'] == 'E01' and 52 <= int(r['原行']) <= 69]
    book = next((ROOT/'F3').glob('*.md')).read_text(encoding='utf-8-sig').splitlines()
    new = [s for s in book if s.startswith('| ') and any(s.startswith('| '+x) for x in 'ABCD')]
    require(len(old) == len(new) == 18, 'F3 row count')
    sig = []
    for a,b in zip(old,new):
        cols = [[z.strip() for z in s.strip('|').split('|')] for s in (a,b)]
        require(len(cols[0]) == len(cols[1]) == 6, 'F3 columns')
        for pos in (0,1,3,4,5):
            require(cols[0][pos] == cols[1][pos], f'F3 original column changed: {cols[0][0]}')
        require('§' in cols[1][2], f'F3 chapter missing: {cols[1][0]}')
        sig.append(cols[1][-1])
    require(sig.count('有条件销项') == 15 and sig.count('结项后') == 3, 'F3 decision split')

def check_relay_packages():
    folder = ROOT / '继保工程'
    catalog = rows('继保工程/工程清单.csv')
    require(len(catalog) == len({item['PFD文件'] for item in catalog}) == 6,
            'Protection PFD catalog membership')
    total_projects = 0
    public_models = 0
    for item in catalog:
        name = item['PFD文件']
        projects = set(item['PF工程名'].split('；'))
        require(int(item['工程数']) == len(projects), f'Protection project count: {name}')
        require((item['空库初始工程数'], item['回导返回码'], item['新增仿真数']) == ('0','0','0'),
                f'Protection PFD round-trip status: {name}')
        log = read_json('继保工程/' + item['回导记录'])
        digest = item['SHA256']
        if 'sha256_before_and_after' in log:
            require(log['sha256_before_and_after'] == digest and set(log['projects']) == projects,
                    f'Protection history import: {name}')
            require(log['empty_workspace_before_import'] and
                    log['executed_commands'] == [{'class':'ComPfdimport','return_code':0}],
                    f'Protection history isolation: {name}')
        elif 'package_sha256' in log:
            require(log['package_sha256'] == digest and set(log['projects']) == projects,
                    f'W1 import: {name}')
            require(log['initial_project_count'] == log['import_rc'] == log['simulation_commands'] == 0,
                    f'W1 import isolation: {name}')
        else:
            require(log['pfd_sha256'] == digest and {log['snapshot']['project']} == projects and
                    log['verified'] and log['configuration_matches_export'] and log['calculation_commands'] == 0,
                    f'W2 import: {name}')
        if item['公开PFD']:
            model = folder / item['公开PFD']
            if model.is_file():
                data = model.read_bytes()
                require(len(data) == int(item['字节']) and hashlib.sha256(data).hexdigest() == digest,
                        f'Protection PFD digest: {name}')
                public_models += 1
        total_projects += len(projects)
    require(total_projects == 14, 'Protection project total')
    print(f'Protection catalog verified: 6 packages, 14 projects, {public_models} local public PFD links.')

def main():
    count = files()
    check_w1()
    check_w2()
    check_register()
    check_relay_packages()
    frozen = next(r['SHA256'] for r in rows('W4/证据索引.csv') if r['编号'] == 'E18')
    schedule = ROOT / '依据/现行逐时调度.csv'
    require(hashlib.sha256(schedule.read_bytes()).hexdigest() == frozen, 'Frozen annual schedule digest')
    subprocess.run([sys.executable, '-B', str(ROOT/'W4'/'verify_values.py')], cwd=ROOT, check=True)
    print(f'TR4 public archive verified: {count} files; W1 10+4; W2 8; F3 18; W4 verified.')

if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        raise SystemExit(str(exc))
