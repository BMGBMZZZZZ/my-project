"""必保时长核算：失去一台储能后，剩余储能能否保证一二级负荷持续供电 H 小时。

用途
    TR4 路线第 3 轮（附录 F）。只核算、不改源模型：读取 cases 仓库 tr4-typical 的方案参数、
    8760 h 标幺曲线和能量层 mgflow/energy.py，原样调用；需要改参数时只在内存里改。

输入（命令行）
    --repo      cases 仓库的 projects/tr4-typical 目录
    --scheme    方案号，如 S7、S2
    --hours     必保时长 H，默认 2
    --soh       校核用的储能健康度（寿命末期容量 / 额定容量），默认 0.8
    --n-lost    失去的储能台数，默认 1（N−1）
    --bridge-h  柴发敏感性中由储能承担的柴发起动、并入时间，默认 0.25 h
    --share-f   一二级负荷占比；不填则取源模型 load.share_F
    --floor     纯离网方案的“三级负荷保电下限 SOC”选项（不填则自动取核算出的固定预留）
    --out       输出目录

输出
    <out>/<方案>_hourly_<场景>.csv   逐时：一二级负荷、H 小时所需电量、所需 SOC、实际 SOC、是否满足
    <out>/<方案>_summary.json        汇总：自检、固定预留、不满足小时数、影响量、柴发敏感性

假设（均写入汇总）
    1. 一二级负荷 = 二级及以上（F 点）= share_F × 全站负荷；必保期间光伏按 0 计（夜间或突然失去光伏），
       另给出“按实际光伏”的对照。
    2. 储能按台均分（源模型为聚合储能，各台 SOC 相同）；失去 n 台后剩余容量、功率按台数比例。
    3. 放电效率取源模型 pcs.eff_discharge；不计站用电与变压器损耗。
    4. 步长 1 h；“此刻”指某小时开始时，SOC 取上一小时末的值。
适用范围
    能量层（铜板）核算；不含网络约束、电压与保护。功率只做 PCS 有功额定的校核。
验算案例
    自检：用同一模块复算 results/<方案>/01_energy.json 的全部汇总值，逐项一致才继续。
    手算：峰值时刻 2 h 所需电量 = 2 × 峰值一二级负荷 ÷ 放电效率，与逐时结果的最大值对照。
"""
from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd


def _merge(a, b):
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(a.get(k), dict):
            _merge(a[k], v)
        else:
            a[k] = copy.deepcopy(v)
    return a


def load_scheme(repo: Path, sid: str) -> dict:
    """与 mgflow/model.py 的 load_scheme 相同：base.json 合并方案文件，再并入 *_override。"""
    base = json.loads((repo / "schemes" / "base.json").read_text(encoding="utf-8"))
    sch = json.loads((repo / "schemes" / f"{sid}.json").read_text(encoding="utf-8"))
    cfg = _merge(base, sch)
    for k in [k for k in cfg if k.endswith("_override")]:
        _merge(cfg[k[: -len("_override")]], cfg.pop(k))
    return cfg


def load_shapes(repo: Path) -> pd.DataFrame:
    """与 mgflow/model.py 的 load_shapes 相同：光伏曲线按 pv_pu 最大值归一。"""
    df = pd.read_csv(repo / "profiles" / "tr4_shapes_8760.csv")
    for c in ("pv_pu", "pv_aged_pu"):
        df[c] = df[c] / df["pv_pu"].max()
    return df


def load_energy_module(repo: Path):
    spec = importlib.util.spec_from_file_location("tr4_energy", repo / "mgflow" / "energy.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_island_with_floor(EN, cfg, scenario, shapes, floor):
    """纯离网选项：SOC 降到 floor 时先切三级负荷，floor 以下的电量只供一二级。

    与 energy.run 的孤网分支相同，只多一条规则；不改源模块。
    """
    sc = EN.SCENARIOS[scenario]
    n = len(shapes)
    load_req = 2 * cfg["load_mw_per_section"] * shapes["load_pu"].to_numpy() * sc["load_factor"]
    pv_av = cfg["pv_mw"] * shapes[sc["pv_shape"]].to_numpy().copy()
    for a, b in sc["cloudy_weeks"]:
        pv_av[a:b] *= sc["cloudy_factor"]
    pcs, dg = cfg["pcs"], cfg["diesel"]
    E, pmax = cfg["ess_mwh"], cfg["ess_mw"]
    ec, ed = pcs["eff_charge"], pcs["eff_discharge"]
    smin, smax = pcs["soc_min"], pcs["soc_max"]
    dg_cap = 2 * dg["sn_mva"] * dg["cos_phi"] if dg["enabled"] else 0.0
    x_share = 1 - cfg["load"]["share_F"]
    soc = pcs["soc_init"]
    rows = []
    for t in range(n):
        req = load_req[t]
        load = req
        pv = pv_av[t]
        shed_x = shed_f = 0.0
        ess = 0.0
        if pv >= load:
            sur = pv - load
            ch = min(sur, pmax, (smax - soc) * E / ec)
            ess = -ch
            pv = load + ch
        else:
            need = load - pv
            dis = min(need, pmax, max(soc - floor, 0.0) * E * ed)
            rem = need - dis
            if rem > 1e-9:
                shed_x = min(rem, req * x_share)
                rem -= shed_x
                extra = min(rem, pmax - dis, max(max(soc, smin) - smin, 0.0) * E * ed - dis)
                extra = max(extra, 0.0)
                dis += extra
                rem -= extra
                if rem > 1e-9 and dg_cap > 0:
                    rem -= min(rem, dg_cap)
                if rem > 1e-9:
                    shed_f = rem
            ess = dis
            load = req - shed_x - shed_f
        soc += (-ess * ec if ess < 0 else -ess / ed) / E
        soc = min(max(soc, 0.0), 1.0)
        rows.append((t, req, load, shed_x, shed_f, pv_av[t], pv, ess, soc))
    return pd.DataFrame(rows, columns=["hour", "load_req_mw", "load_mw", "shed_x_mw", "shed_f_mw", "pv_avail_mw", "pv_mw", "ess_mw", "soc"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--scheme", required=True)
    ap.add_argument("--hours", type=int, default=2)
    ap.add_argument("--soh", type=float, default=0.8)
    ap.add_argument("--n-lost", type=int, default=1)
    ap.add_argument("--bridge-h", type=float, default=0.25)
    ap.add_argument("--share-f", type=float, default=None)
    ap.add_argument("--floor", type=float, default=None)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    repo, out, sid, H = Path(a.repo), Path(a.out), a.scheme, a.hours
    out.mkdir(parents=True, exist_ok=True)
    EN = load_energy_module(repo)
    cfg = load_scheme(repo, sid)
    shapes = load_shapes(repo)
    regimes = ["grid", "island"] if cfg.get("grid_connected") else ["island"]
    summary = {"scheme": sid, "name": cfg.get("name"), "regimes": regimes,
               "inputs": {"hours": H, "soh": a.soh, "n_lost": a.n_lost, "bridge_h": a.bridge_h, "share_f_override": a.share_f}}

    # 1 自检：复算源模型的能量层汇总
    ref = json.loads((repo / "results" / sid / "01_energy.json").read_text(encoding="utf-8"))["result"]
    check = {}
    for rg in regimes:
        for s in EN.SCENARIOS:
            got = json.loads(json.dumps(EN.summary(EN.run(cfg, rg, s, shapes), rg)))
            check[f"{rg}/{s}"] = got == ref[f"{rg}/{s}"]
    summary["self_check_01_energy"] = check
    if a.share_f is not None:
        cfg["load"]["share_F"] = a.share_f
    if not all(check.values()):
        (out / f"{sid}_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
        raise SystemExit(f"自检不通过：{check}")

    # 2 参数
    pcs = cfg["pcs"]
    smin, ed, sres0 = pcs["soc_min"], pcs["eff_discharge"], pcs["soc_island_reserve"]
    n_ess = cfg["n_ess"]
    frac = (n_ess - a.n_lost) / n_ess
    e_rem_bol = cfg["ess_mwh"] * frac
    e_rem_eol = e_rem_bol * a.soh
    p_rem = cfg["ess_mw"] * frac
    share_f, pf_f = cfg["load"]["share_F"], cfg["load"]["pf_F"]
    dg = cfg["diesel"]
    p_dg = 2 * dg["sn_mva"] * dg["cos_phi"]
    summary["parameters"] = {
        "n_ess": n_ess, "ess_mw": cfg["ess_mw"], "ess_mwh": cfg["ess_mwh"], "per_unit_mw": cfg["ess_mw"] / n_ess,
        "per_unit_mwh": cfg["ess_mwh"] / n_ess, "remaining_units": n_ess - a.n_lost, "remaining_mw": p_rem,
        "remaining_mwh_bol": e_rem_bol, "remaining_mwh_eol": e_rem_eol, "soc_min": smin,
        "soc_island_reserve_source": sres0, "eff_discharge": ed, "share_F": share_f, "pf_F": pf_f,
        "load_mw_per_section": cfg["load_mw_per_section"], "diesel_mw_total": p_dg, "diesel_enabled_in_source": dg["enabled"],
    }

    # 3 逐时核算
    res = {}
    cfg_eol = copy.deepcopy(cfg)
    cfg_eol["ess_mwh"] = cfg["ess_mwh"] * a.soh
    for s, sc in EN.SCENARIOS.items():
        lf = sc["load_factor"]
        p_f = share_f * 2 * cfg["load_mw_per_section"] * shapes["load_pu"].to_numpy() * lf
        pv_av = cfg["pv_mw"] * shapes[sc["pv_shape"]].to_numpy().copy()
        for x0, x1 in sc["cloudy_weeks"]:
            pv_av[x0:x1] *= sc["cloudy_factor"]
        n = len(p_f)
        win = np.array([[p_f[(t + k) % n] for k in range(H)] for t in range(n)])
        win_pv = np.array([[pv_av[(t + k) % n] for k in range(H)] for t in range(n)])
        e_need = win.sum(axis=1) / ed
        e_need_pv = np.clip(win - win_pv, 0, None).sum(axis=1) / ed
        e_need_dg = (np.clip(win - p_dg, 0, None).sum(axis=1) + a.bridge_h * p_f) / ed
        req = smin + e_need / e_rem_eol
        req_pv = smin + e_need_pv / e_rem_eol
        req_dg = smin + e_need_dg / e_rem_eol
        r_fixed = math.ceil(req.max() * 100 - 1e-9) / 100
        item = {
            "peak_F_mw": round(float(p_f.max()), 3), "peak_F_mva": round(float(p_f.max() / pf_f), 3),
            "pcs_power_ok": bool(p_f.max() / pf_f <= p_rem), "peak_ratio_to_remaining_mw": round(float(p_f.max() / p_rem), 3),
            "e_need_max_mwh": round(float(e_need.max()), 3), "hand_check_mwh": round(float(H * p_f.max() / ed), 3),
            "hour_of_max": int(e_need.argmax()), "req_soc_max": round(float(req.max()), 4), "reserve_fixed": r_fixed,
            "req_soc_p50": round(float(np.median(req)), 4), "req_soc_min": round(float(req.min()), 4),
            "req_soc_max_with_actual_pv": round(float(req_pv.max()), 4),
            "req_soc_max_with_diesel": round(float(req_dg.max()), 4),
            "hours_source_reserve_insufficient": int((req > sres0 + 1e-9).sum()),
        }
        hourly = pd.DataFrame({"hour": shapes["hour"], "p_f_mw": p_f, "e_need_mwh": e_need, "req_soc": req,
                               "req_soc_actual_pv": req_pv, "req_soc_diesel": req_dg})
        # 实际 SOC 轨迹（寿命末期容量），检查“此刻失去一台储能”时是否满足
        for rg in regimes:
            traj = EN.run(cfg_eol, rg, s, shapes)
            soc_start = np.concatenate([[cfg["pcs"]["soc_init"]], traj["soc"].to_numpy()[:-1]])
            ok = soc_start >= req - 1e-9
            ok_pv = soc_start >= req_pv - 1e-9
            hourly[f"soc_start_{rg}_eol"] = soc_start
            hourly[f"ok_{rg}"] = ok
            item[f"{rg}_eol_actual_soc"] = {"soc_min": round(float(soc_start.min()), 4),
                                            "hours_fail_pv0": int((~ok).sum()), "hours_fail_actual_pv": int((~ok_pv).sum())}
        res[s] = item
        hourly.to_csv(out / f"{sid}_hourly_{s}.csv", index=False, encoding="utf-8-sig", float_format="%.5f")
    summary["guarantee"] = res

    # 4 影响：并网方案把预留改成新值（首年额定容量，与源结果同口径）；纯离网方案给保电下限选项
    r_new = res["base"]["reserve_fixed"]
    summary["reserve_recommended_base"] = r_new
    impact = {}
    if "grid" in regimes:
        cfg_new = copy.deepcopy(cfg)
        cfg_new["pcs"]["soc_island_reserve"] = r_new
        for s in EN.SCENARIOS:
            old = EN.summary(EN.run(cfg, "grid", s, shapes), "grid")
            new = EN.summary(EN.run(cfg_new, "grid", s, shapes), "grid")
            impact[f"grid/{s}"] = {"reserve_old": sres0, "reserve_new": r_new,
                                   "pv_used_pct": [old["pv_used_pct"], new["pv_used_pct"]],
                                   "import_mwh": [old["import_mwh"], new["import_mwh"]],
                                   "shed_mwh": [old["shed_mwh"], new["shed_mwh"]],
                                   "states_old": old["states_triggered"], "states_new": new["states_triggered"]}
        # 新预留下复核：寿命末期轨迹全年满足
        cfg_new_eol = copy.deepcopy(cfg_eol)
        cfg_new_eol["pcs"]["soc_island_reserve"] = r_new
        for s, sc in EN.SCENARIOS.items():
            hourly = pd.read_csv(out / f"{sid}_hourly_{s}.csv", encoding="utf-8-sig")
            traj = EN.run(cfg_new_eol, "grid", s, shapes)
            soc_start = np.concatenate([[cfg["pcs"]["soc_init"]], traj["soc"].to_numpy()[:-1]])
            impact[f"grid/{s}"]["hours_fail_with_new_reserve_eol"] = int((soc_start < hourly["req_soc"].to_numpy() - 1e-9).sum())
    else:
        floor = a.floor if a.floor is not None else r_new
        for s, sc in EN.SCENARIOS.items():
            base_df = EN.run(cfg, "island", s, shapes)
            opt = run_island_with_floor(EN, cfg, s, shapes, floor)
            x_share = 1 - share_f
            base_shed_x = np.minimum(base_df["shed_mw"], base_df["load_req_mw"] * x_share)
            base_shed_f = base_df["shed_mw"] - base_shed_x
            opt_eol = run_island_with_floor(EN, cfg_eol, s, shapes, floor)
            hourly = pd.read_csv(out / f"{sid}_hourly_{s}.csv", encoding="utf-8-sig")
            soc_start = np.concatenate([[cfg["pcs"]["soc_init"]], opt_eol["soc"].to_numpy()[:-1]])
            cfg_dg_eol = copy.deepcopy(cfg_eol)
            cfg_dg_eol["diesel"]["enabled"] = True
            dg_traj = EN.run(cfg_dg_eol, "island", s, shapes)
            soc_dg = np.concatenate([[cfg["pcs"]["soc_init"]], dg_traj["soc"].to_numpy()[:-1]])
            impact[f"island/{s}"] = {
                "hours_fail_pv0_diesel_on_eol": int((soc_dg < hourly["req_soc_diesel"].to_numpy() - 1e-9).sum()),
                "dg_mwh_diesel_on_eol": round(float(dg_traj.dg_mw.sum()), 1),
                "floor": floor,
                "served_pct": [round(100 * base_df.load_mw.sum() / base_df.load_req_mw.sum(), 3),
                               round(100 * opt.load_mw.sum() / opt.load_req_mw.sum(), 3)],
                "shed_x_mwh": [round(float(base_shed_x.sum()), 1), round(float(opt.shed_x_mw.sum()), 1)],
                "shed_f_mwh": [round(float(base_shed_f.sum()), 1), round(float(opt.shed_f_mw.sum()), 1)],
                "shed_f_hours": [int((base_shed_f > 1e-6).sum()), int((opt.shed_f_mw > 1e-6).sum())],
                "hours_fail_pv0_with_floor_eol": int((soc_start < hourly["req_soc"].to_numpy() - 1e-9).sum()),
                "hours_fail_actual_pv_with_floor_eol": int((soc_start < hourly["req_soc_actual_pv"].to_numpy() - 1e-9).sum()),
            }
    summary["impact"] = impact
    (out / f"{sid}_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
