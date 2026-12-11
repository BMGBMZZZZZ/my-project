"""7 号方案（图 5.2-7 接线）相过流与复压闭锁过流（VCOC）窗口初算（两区口径）。

只读 PR #20 归档的 scheme7/windows.csv 与 scheme7/relay_measurements.csv，不重算故障。
用法: python -I -B vcoc_recheck_s7.py <归档 scheme7 目录> <输出目录> [short|both] [U_set]
  short（默认）= PCS 1.5 In 持续（2026-12-10 已确认），输出 *_k15.csv；both = 1.5/1.1 In 两档取最不利（保守对照，v0.6 口径）
  U_set = 低电压元件定值（线电压标幺值），默认 0.60；取其他值时文件名加 _uNN（如 0.40 → _u40）。研究基准为 short 0.40（2026-12-10 确认）

口径（研究假设，待整定人员确认）:
- 原过流 F-3/B-1: 下限 = 1.2*1.5/0.95*I_Lmax（归档值）；上限 = 区末两相/两相接地最小 CT 电流 / 1.5（归档口径）。
- 复压闭锁过流: 电流元件下限 = 1.2/0.95*I_Lmax（不计自启动系数 1.5，自启动、再加速时由电压元件闭锁）；
  无方向时另须躲区外故障：下限 >= 1.2 * max(CT 电流 | 本地线电压 < U_set 的区外相间故障)；
  带方向（正向指向被保护支路）时不计反向的区外故障。
- 电压元件: U_set = 0.60 Un（线电压），灵敏系数 U_set / 区末故障本地线电压最大值 >= 1.3。
- 负序族: 孤岛状态按样本名分 y2（负序导纳）与 suppressed（负序抑制）；并网 G01 用全部样本。
"""
import csv, sys, math
from pathlib import Path

src = Path(sys.argv[1]); out = Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
# 第三个参数：孤岛下 PCS 电流取哪一档样本。short（默认）= 只取短时样本（PCS 1.5 In，已确认可持续 10 s）；
# both = 短时 1.5 In 与持续 1.1 In 两档取最不利（保守对照）。并网 G01 样本不受此参数影响。
STAGE = sys.argv[3] if len(sys.argv) > 3 else 'short'
if STAGE not in ('short', 'both'):
    sys.exit('第三个参数只能是 short 或 both')
U_SET_ARG = float(sys.argv[4]) if len(sys.argv) > 4 else 0.60
TAG = ('' if STAGE == 'both' else '_k15') + ('' if abs(U_SET_ARG - 0.60) < 1e-9 else f'_u{round(U_SET_ARG * 100):02d}')
LAYOUT = 'drawing_5_2_7'
U_SET, KSEN_V, KREL, KRE, KSEN = U_SET_ARG, 1.3, 1.2, 0.95, 1.5
W = [r for r in csv.DictReader(open(src/'windows.csv', encoding='utf-8-sig')) if r['layout'] == LAYOUT]
M = [r for r in csv.DictReader(open(src/'relay_measurements.csv', encoding='utf-8-sig')) if r['layout'] == LAYOUT]
DOWN = {'LF1': {'F1','X1'}, 'LF2': {'F2','X2'}, 'FX1': {'X1'}, 'FX2': {'X2'}, 'BC10': {'L2','F2','X2'},
        'PV1': {'PV1'}, 'PV2': {'PV2'}, 'ESS1': {'ESS1'}, 'ESS2': {'ESS2'}}
idx = {}
for r in M:
    idx.setdefault((r['state'], r['relay']), []).append(r)

def fam_of(state, sample):
    if state == 'G01':
        return 'grid'
    if STAGE == 'short' and not sample.startswith('short_'):
        return None
    return 'y2' if 'y2' in sample else ('suppressed' if 'suppress' in sample else sample)

rows = []
for w in W:
    rel, st = w['relay'], w['state']
    if rel not in DOWN:
        continue
    IL = float(w['ILmax_A']); lo_oc = float(w['lower_A'])
    pe = set(w['protected_end'].split('|'))
    recs = idx.get((st, rel), [])
    fams = sorted({fam_of(st, r['sample']) for r in recs} - {None})
    for fam in fams:
        fr = [r for r in recs if fam_of(st, r['sample']) == fam]
        zone = [r for r in fr if r['fault_bus'] in pe and r['fault_type'] in ('2ph', '2phg')]
        if not zone:
            continue
        imin = min(float(r['i_A']) for r in zone)
        up = imin / KSEN
        vz = max(float(r['local_vpp_pu']) for r in fr if r['fault_bus'] in pe and r['fault_type'] in ('3ph','2ph','2phg'))
        ext = [r for r in fr if r['fault_bus'] not in DOWN[rel] and r['fault_type'] in ('3ph','2ph','2phg')
               and float(r['local_vpp_pu']) < U_SET]
        ext_max = max((float(r['i_A']) for r in ext), default=0.0)
        ext_at = max(ext, key=lambda r: float(r['i_A']), default=None)
        is_oc3 = w['formula'] in ('F-3', 'B-1')
        lo_v_dir = KREL / KRE * IL if is_oc3 else lo_oc
        lo_v_nd = max(lo_v_dir, KREL * ext_max)
        v_ok = vz <= U_SET / KSEN_V
        rows.append({
            'state': st, 'relay': rel, 'formula': w['formula'], 'family': fam, 'IL_max_A': round(IL, 1),
            'upper_A': round(up, 1), 'oc_lower_A': round(lo_oc, 1), 'oc_ok': lo_oc <= up,
            'vcoc_dir_lower_A': round(lo_v_dir, 1), 'vcoc_dir_ok': (lo_v_dir <= up) and v_ok,
            'ext_max_lowV_A': round(ext_max, 1),
            'ext_at': f"{ext_at['fault_bus']}/{ext_at['fault_type']}" if ext_at else '',
            'vcoc_nd_lower_A': round(lo_v_nd, 1), 'vcoc_nd_ok': (lo_v_nd <= up) and v_ok,
            'zone_vpp_max_pu': round(vz, 4), 'voltage_ok': v_ok,
            'IL_ceiling_vcoc_A': round(up * KRE / KREL, 1) if is_oc3 else '',
        })

with open(out/f'vcoc_s7_windows{TAG}.csv', 'w', newline='', encoding='utf-8-sig') as f:
    wr = csv.DictWriter(f, fieldnames=list(rows[0].keys())); wr.writeheader(); wr.writerows(rows)

# 三区覆盖（7 号）：区 1 并网；区 2 孤岛多源；区 3 孤岛单源或分段
ZONES = {'区1并网': ['G01'],
         '区2孤岛·多源': ['I01_PV_2ESS', 'I01_2ESS', 'Iclosed_DG1_2ESS', 'Iclosed_DG2_2ESS'],
         '区2孤岛·单源或分段': ['I01_ES2', 'Iopen_2ESS', 'Iopen_ES2', 'Iopen_DG2_sectionII']}
ZONES['区2孤岛·全部'] = ZONES['区2孤岛·多源'] + ZONES['区2孤岛·单源或分段']
summ = []
for rel in ('LF1', 'LF2', 'FX1', 'FX2', 'BC10'):
    for zn, sts in ZONES.items():
        for fam in (('grid',) if zn == '区1并网' else ('y2', 'suppressed')):
            sel = [r for r in rows if r['relay'] == rel and r['state'] in sts and r['family'] == fam]
            if not sel:
                continue
            for kind, lo_key in (('过流', 'oc_lower_A'), ('复压闭锁过流·方向', 'vcoc_dir_lower_A'), ('复压闭锁过流·无方向', 'vcoc_nd_lower_A')):
                lo = max(r[lo_key] for r in sel); up = min(r['upper_A'] for r in sel)
                vok = all(r['voltage_ok'] for r in sel) or kind == '过流'
                summ.append({'relay': rel, 'zone': zn, 'family': fam, 'principle': kind,
                             'states': '|'.join(r['state'] for r in sel), 'lower_A': lo, 'upper_A': up,
                             'window': 'yes' if (lo <= up and vok) else 'no',
                             'ratio_upper_to_lower': round(up / lo, 3) if lo > 0 else ''})
with open(out/f'vcoc_s7_zones{TAG}.csv', 'w', newline='', encoding='utf-8-sig') as f:
    wr = csv.DictWriter(f, fieldnames=list(summ[0].keys())); wr.writeheader(); wr.writerows(summ)
print(f'windows rows {len(rows)}, zone rows {len(summ)}')
