"""Offline comparison for the five S7 native relay runs. No PowerFactory session is used."""
import argparse
import csv
import gzip
import json
import math
from bisect import bisect_left, bisect_right
from pathlib import Path

ROOT = Path(__file__).resolve().parent
E4 = ROOT.parent / "tr4_v03_20261211/e4_s7_reaccel/base/traces"
CASES = {
    # fault location, unavailable relay, sole intended output
    "X1_all": ("X1", None, "FX1"),
    "X1_FX1": ("X1", "FX1", "LF1"),
    "F2_all": ("F2", None, "LF2"),
    "F2_LF2": ("F2", "LF2", "BC10"),
    "normal_all": (None, None, None),
}
REFERENCE = {
    "X1": ("I01_ES2_B1_FX1_3ph_P10_J1_N2", "FX1", 0.76),
    "F2": ("I01_ES2_A1_LF2_3ph_P10_J3_N2", "BC10", 1.16),
}
DELAY = {"FX1": .2, "LF1": .4, "LF2": .4, "BC10": .6}
FAULT_S, CB_S = .5, .06
POINTS = (.49, .55, .60, .70)
CHANNELS = {**{k+"_current_ka": 1000.0 for k in DELAY},
            "L1_voltage_pu": 1., "L2_voltage_pu": 1.}
EPS = 1.e-9


def load_wave(path, required):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        cols = set(reader.fieldnames or [])
        missing = (set(required) | {"time_s"}) - cols
        if missing:
            raise ValueError(f"{path.name}: missing {sorted(missing)}")
        selected = cols & (set(required) | {"time_s", "ESS2_trip"} |
                           {a+s for a in DELAY for s in ("_uv_syout", "_ioc_sy_s", "_relay_syout")})
        wave = [{k: float(row[k]) for k in selected} for row in reader]
    if len(wave) < 2 or any(not math.isfinite(x) for row in wave for x in row.values()):
        raise ValueError(f"{path.name}: missing or nonfinite samples")
    times = [row["time_s"] for row in wave]
    if any(b < a - EPS for a,b in zip(times,times[1:])):
        raise ValueError(f"{path.name}: unordered samples")
    if times[0] > EPS or times[-1] < max(POINTS)-EPS:
        raise ValueError(f"{path.name}: incomplete recording")
    return wave


def transitions(wave, signal, high):
    """Use file order, including every pre-event and post-event sample at equal t."""
    result = []
    previous = wave[0][signal] >= .5
    for row in wave[1:]:
        state = row[signal] >= .5
        if state != previous and state == high:
            result.append(round(row["time_s"], 9))
        previous = state
    return result


def first(xs):
    return xs[0] if xs else None


def diff_ms(a,b):
    return None if a is None or b is None else round(1000*(a-b),6)


def interpolate(wave, t):
    """Linear interpolation within a continuous segment, exact matches use the last sample."""
    times = [r["time_s"] for r in wave]
    right = bisect_right(times,t+EPS)
    if not right:
        raise ValueError("sample precedes trace")
    p = wave[right-1]
    if abs(p["time_s"]-t) < EPS:
        return {k: p[k]*factor for k,factor in CHANNELS.items()}
    if right >= len(times):
        raise ValueError("sample exceeds trace")
    q = wave[right]
    if p["time_s"] < FAULT_S-EPS and q["time_s"] > FAULT_S+EPS:
        raise ValueError("interpolation would cross fault inception")
    f = (t-p["time_s"])/(q["time_s"]-p["time_s"])
    return {k: (p[k]+f*(q[k]-p[k]))*factor for k,factor in CHANNELS.items()}


def compare_points(wave, prior, end):
    points = []
    for t in POINTS:
        if t >= end - EPS:
            continue
        new, old = interpolate(wave,t), interpolate(prior,t)
        for k in CHANNELS:
            delta = new[k]-old[k]
            points.append({"time_s":t, "point":k.split("_")[0],
                           "unit":"A" if k.endswith("_ka") else "pu",
                           "native":round(new[k],9), "e4":round(old[k],9),
                           "delta":round(delta,9), "absolute_error":round(abs(delta),9),
                           "relative_error_pct":round(100*delta/old[k],6) if abs(old[k])>1.e-9 else None})
    return points


def assess(case, evidence, legacy):
    fault, blocked, expected = CASES[case]
    required = set(CHANNELS)
    for tag in DELAY:
        required.add(tag+"_cb_mclosed")
        if tag != blocked:
            required.update((tag+"_ioc_sy_s", tag+"_relay_syout"))
    wave = load_wave(evidence/(case+".csv"), required)
    step_ms = round(max(b["time_s"]-a["time_s"] for a,b in zip(wave,wave[1:]))*1000,6)
    errors, relay_info = [], {}
    for tag in DELAY:
        cb, ioc, out = tag+"_cb_mclosed", tag+"_ioc_sy_s", tag+"_relay_syout"
        active = tag != blocked
        if wave[0][cb] < .5:
            errors.append(f"{tag} 初始分位")
        if active and (wave[0][out] >= .5 or wave[0][ioc] >= .5):
            errors.append(f"{tag} 初始已有保护信号")
        starts = transitions(wave,ioc,True) if active else []
        returns = transitions(wave,ioc,False) if active else []
        trips = transitions(wave,out,True) if active else []
        opened = transitions(wave,cb,False)
        reclosed = transitions(wave,cb,True)
        pickup, trip, opening = first(starts), first(trips), first(opened)
        travel = diff_ms(opening,trip)
        # One output-grid interval is the observable time resolution, not a device tolerance.
        cb_ok = (travel >= 0 and abs(travel-60.) <= step_ms + 1e-5) if travel is not None else None
        if trips or opened:
            if tag != expected:
                errors.append(f"{tag} 非预期出口或分闸")
            if trip is None or opening is None:
                errors.append(f"{tag} 出口与开断未配对")
            elif not cb_ok:
                errors.append(f"{tag} 分闸延迟偏离 60 ms 超过一个采样间隔")
            if trip is not None and (pickup is None or pickup > trip + EPS):
                errors.append(f"{tag} 出口前未见启动")
            if trip is not None and trip < FAULT_S - EPS:
                errors.append(f"{tag} 故障前出口")
        if starts and (not fault or starts[0] < FAULT_S-EPS):
            errors.append(f"{tag} 无故障时启动")
        if len(trips)>1 or len(opened)>1 or reclosed:
            errors.append(f"{tag} 重复出口、分闸或重合")
        if tag == expected and (not trips or not opened):
            errors.append(f"{tag} 未完成预期动作")
        relay_info[tag] = dict(in_service=active, pickup_s=pickup, reset_s=first(returns), trip_s=trip,
                               open_s=opening, close_at_end=wave[-1][cb]>=.5, pickup_edges_s=starts,
                               reset_edges_s=returns, trip_edges_s=trips, open_edges_s=opened,
                               reclose_edges_s=reclosed, pickup_to_trip_ms=diff_ms(trip,pickup),
                               trip_to_open_ms=travel, cb_error_ms=diff_ms(opening,trip+CB_S) if trip is not None else None,
                               cb_60ms_within_one_sample=cb_ok)
        uv=tag+"_uv_syout"
        if active and uv in wave[0]:
            relay_info[tag]["uv_yout_edges_s"] = transitions(wave,uv,True)
    tripped = [tag for tag,r in relay_info.items() if r["trip_s"] is not None]
    opened = [tag for tag,r in relay_info.items() if r["open_s"] is not None]
    if wave[-1]["time_s"] < FAULT_S + max(DELAY.values()) + CB_S - EPS:
        errors.append("观察时间不足以排除最慢一级越级")
    pcs_trip = any(r.get("ESS2_trip",0.)>=.5 for r in wave) if "ESS2_trip" in wave[0] else None
    if pcs_trip:errors.append("ESS2 跳闸")
    result = dict(fault=fault,blocked_relay=blocked,expected=expected,relays=relay_info,
                  tripped=tripped,opened=opened,unexpected_operations=sorted((set(tripped)|set(opened))-{expected}),
                  max_sample_interval_ms=step_ms,end_s=round(wave[-1]["time_s"],9),pcs_trip=pcs_trip,
                  observations=errors,sequence_ok=not errors)
    if fault:
        ref,forced,old_open = REFERENCE[fault]
        target = relay_info[expected]
        nominal = FAULT_S + DELAY[expected]
        first_open = min((r["open_s"] for r in relay_info.values() if r["open_s"] is not None),default=math.inf)
        values = compare_points(wave,legacy[fault],min(old_open,first_open))
        duty = {}
        for unit in ("A","pu"):
            group = [r for r in values if r["unit"]==unit]
            duty[unit] = max(group,key=lambda r:r["absolute_error"]) if group else None
        result.update(nominal_trip_s=round(nominal,6),nominal_open_s=round(nominal+CB_S,6),
                      trip_delta_ms=diff_ms(target["trip_s"],nominal),
                      open_delta_ms=diff_ms(target["open_s"],nominal+CB_S),
                      e4_id=ref,e4_forced=forced,e4_forced_s=old_open,
                      e4_same_breaker=forced==expected,
                      e4_open_delta_ms=diff_ms(target["open_s"],old_open) if forced==expected else None,
                      samples=values,largest_absolute_error=duty)
    return result


def fmt(v,d=4):
    return "—" if v is None else f"{v:.{d}f}"


def report(results):
    lines=["# 7 号原生继电器与 E4 波形对照", "",
           "故障施加于 0.500 s。时刻从仿真开始计，按采样顺序取首次跳变，同一时标的事件前后样本均保留。下表取预期出口间隔，非预期动作另列。", "",
           "| 用例 | 预期出口 | 启动 s | 出口 s | 分闸 s | 理论分闸 s | 分闸偏差 ms | 出口至分闸 ms |",
           "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for name,r in results.items():
        tag=r["expected"]
        t=r["relays"].get(tag,{})
        cells=[name,tag or "无"]+[fmt(t.get(k),6) for k in ("pickup_s","trip_s","open_s")]
        cells += [fmt(r.get("nominal_open_s"),3), fmt(r.get("open_delta_ms"),3), fmt(t.get("trip_to_open_ms"),3)]
        lines.append("| "+" | ".join(cells)+" |")
    lines += ["","理论时刻按故障起点加 0.2 / 0.4 / 0.6 s 整定延时，再加 60 ms 开断时间。偏差为原生值减理论值。60 ms 核查以一个最大采样间隔为读数分辨率。启动取过流元件，出口取整机信号，不把瞬时启动视为误跳。",""]
    for name,r in results.items():
        starts="、".join(f"{t} {fmt(v['pickup_s'],6)} s" for t,v in r["relays"].items() if v["pickup_s"] is not None)
        status="，".join(r["observations"]) or "出口与分闸对象符合预期"
        lines.append(f"- **{name}**　启动 {starts or '无'}。分闸 {'、'.join(r['opened']) or '无'}。{status}。")
    lines += ["","## 同一故障开断前的量测差异","",
              "X1 取 B1、1 s 惯量，F2 取 A1、3 s 惯量。两者均为单 ES2 合母联，每回 1 MW、平方转矩。E4 在 X1 强开 FX1，在 F2 强开 BC10。仅同一开关可比较开断时刻。","",
              "| 用例 | 最大电流绝对差 A | 测点及时间 | 最大电压绝对差 p.u. | 测点及时间 | 与 E4 强开时刻差 ms |",
              "| --- | ---: | --- | ---: | --- | ---: |"]
    for name,r in results.items():
        if not r["fault"]:continue
        cells=[name]
        for unit,n in (("A",3),("pu",7)):
            v=r["largest_absolute_error"][unit]
            cells.extend([fmt(v["absolute_error"],n), f"{v['point']} / {v['time_s']:.2f} s"] if v else ["—","—"])
        cells.append(fmt(r["e4_open_delta_ms"],3) if r["e4_same_breaker"] else "开关不同")
        lines.append("| "+" | ".join(cells)+" |")
    lines += ["","在 0.49、0.55、0.60、0.70 s 分别线性插值，排除已经开断的时点。电流按一次侧 A 比较，电压为 L1、L2 标幺值。各点原值、差值、相对偏差和全部保护时标见 [comparison.json](comparison.json)。",
              "","时间和量测一致性仅限这些工况。E4 在开断后 1 ms 撤除故障。电源侧开断后，隔离区电机仍可能短时馈电，不能仅从开关分位推断故障点总电流已归零。"]
    return "\n".join(lines)+"\n"


def compare(evidence=ROOT/"evidence", legacy_folder=E4):
    legacy = {key:load_wave(legacy_folder/(entry[0]+".csv.gz"),CHANNELS) for key,entry in REFERENCE.items()}
    return {case:assess(case,evidence,legacy) for case in CASES}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence",type=Path,default=ROOT/"evidence")
    parser.add_argument("--output",type=Path,default=ROOT)
    parser.add_argument("--legacy",type=Path,default=E4)
    args=parser.parse_args()
    data=compare(args.evidence,args.legacy)
    md=report(data)
    args.output.mkdir(parents=True,exist_ok=True)
    (args.output/"comparison.json").write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    (args.output/"comparison.md").write_text(md,encoding="utf-8")
    print("Compared",len(data),"cases. Sequence flags:",[name for name,r in data.items() if not r["sequence_ok"]])


if __name__=="__main__":
    main()
