"""Build tables, modes, contingencies, sections, hourly curves and limits of the handover.

Every table is a list of rows (dicts) with its column list. Column names
carry their unit (``_kv``, ``_mva``, ``_pu``, ``_percent`` ...); the PowerFactory
object name is the element ID (column ``pf_name``). Values the source data
lack and the study sets are listed per row in ``assumed`` (``field: basis``,
separated by `` | ``); empty means the row holds source data only.

Where the framework decided something differently from the source data
(generator neutral isolated, generator 10.5 kV, x''d 0.18, OLTC on the main
transformers), the table holds the study value, and ``assumed`` says so.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from ..topology import NO_EVENT, Contingency, analyse
from .common import Inputs, read_rows

NA = "NA"  # not in the source data; allowed only where the manifest says so
STATION_PREFIXES = {"BUS_NEW_35": "新能源站", "BUS_LOAD_35": "负荷站", "BUS_LOAD_10": "负荷站"}

Table = tuple[list[str], list[dict[str, Any]]]


def _join(items: Sequence[str]) -> str:
    return " | ".join(items) or "-"


def _num(x: Any) -> Any:
    return NA if x is None else x


# ---------------------------------------------------------------- build tables

def bus_table(inp: Inputs) -> Table:
    cols = ["bus_id", "pf_name", "name", "vn_kv", "role", "station", "assumed"]
    rows = []
    for b in inp.data["buses"]:
        if b["kind"] != "ac":
            continue  # framework 2: the DC side is not modelled
        bid = b["id"]
        if bid in inp.network.grid_buses:
            role, station = "external_grid", "外网等值"
        elif bid in inp.network.station_buses:
            role, station = "station_main", next(v for k, v in STATION_PREFIXES.items() if bid.startswith(k))
        elif bid.endswith("_LV"):
            role, station = "converter_lv", "新能源站"
        else:
            role, station = "collector_end", "新能源站"
        rows.append({"bus_id": bid, "pf_name": bid, "name": b["name"], "vn_kv": float(b["vn_kv"]), "role": role, "station": station,
                     "assumed": "vn_kv: 外网等值母线由 cases v2 增加（方案 C）" if role == "external_grid" else "-"})
    return cols, rows


def line_table(inp: Inputs) -> Table:
    cols = ["line_id", "pf_name", "name", "from_bus", "to_bus", "length_km", "parallel", "r_ohm_per_km", "x_ohm_per_km", "c_nf_per_km",
            "r0_ohm_per_km", "x0_ohm_per_km", "c0_nf_per_km", "b1_us_per_km", "rated_current_ka", "conductor_mm2", "material",
            "insulation", "installation", "operating_temperature_c", "sc_end_temperature_c", "assumed"]
    f = float(inp.data["base"]["frequency_hz"])
    rows = []
    for ln in inp.data["lines"]:
        sc = ln.get("iec_sc_reference") or {}
        rows.append({
            "line_id": ln["id"], "pf_name": ln["id"], "name": ln["name"], "from_bus": ln["from_bus"], "to_bus": ln["to_bus"],
            "length_km": ln["length_km"], "parallel": ln["parallel"], "r_ohm_per_km": ln["r_ohm_per_km"], "x_ohm_per_km": ln["x_ohm_per_km"],
            "c_nf_per_km": ln["c_nf_per_km"], "r0_ohm_per_km": ln["r0_ohm_per_km"], "x0_ohm_per_km": ln["x0_ohm_per_km"],
            "c0_nf_per_km": ln["c0_nf_per_km"], "b1_us_per_km": 2 * math.pi * f * ln["c_nf_per_km"] * 1e-3,
            "rated_current_ka": ln["max_i_ka"], "conductor_mm2": ln["conductor_mm2"], "material": ln["material"],
            "insulation": ln["insulation"], "installation": ln["installation"], "operating_temperature_c": ln["operating_temperature_c"],
            "sc_end_temperature_c": sc.get("IEC 短路温度(C)", NA),
            "assumed": _join([
                "c_nf_per_km: 由导出电纳按 50 Hz 换算（base.frequency_basis = assumption）",
                "rated_current_ka: 取源数据额定电流，热稳定基准待确认（engineering_notes.line_ampacity）",
                "r0/x0/c0: 源数据零序参数，非实测（engineering_notes.sequence）",
            ]),
        })
    return cols, rows


def transformer_table(inp: Inputs) -> Table:
    cols = ["tr_id", "pf_name", "name", "hv_bus", "lv_bus", "sn_mva", "vn_hv_kv", "vn_lv_kv", "uk_percent", "ukr_percent", "x_over_r",
            "pcu_kw", "pfe_kw", "i0_percent", "vector_group", "hv_connection", "lv_connection", "phase_shift_degree",
            "uk0_percent", "zero_sequence_placeholder", "oltc", "tap_side", "tap_neutral", "tap_min", "tap_max", "tap_step_percent",
            "oltc_controlled_bus", "oltc_target_vm_pu", "oltc_deadband_pu", "oltc_parallel", "oltc_blocked_when", "assumed"]
    tap = inp.config["tap_control"]
    rows = []
    for t in inp.data["transformers"]:
        changer = t.get("tap_changer")
        oltc = changer is not None
        sc = t.get("sc_reference") or {}
        assumed = ["pfe_kw = 0、i0_percent = 0: 源数据无空载损耗与空载电流（engineering_notes.trafo_losses）",
                   "ukr_percent、pcu_kw: 由 uk 与 X/R 推算",
                   "uk0_percent: 源数据零序为高阻占位值，非实测"]
        if oltc:
            assumed.append("oltc: 研究用更正，35 kV 侧 ±3×2.5%（典型值，假设；源数据“无”）")
            assumed.append("oltc 控制参数: 配置 tap_control（框架 6.3），目标 1.00、死区 ±1.25% 为 2026-12-07 确认的建议值")
        rows.append({
            "tr_id": t["id"], "pf_name": t["id"], "name": t["name"], "hv_bus": t["hv_bus"], "lv_bus": t["lv_bus"], "sn_mva": t["sn_mva"],
            "vn_hv_kv": t["vn_hv_kv"], "vn_lv_kv": t["vn_lv_kv"], "uk_percent": t["vk_percent"], "ukr_percent": t["vkr_percent"],
            "x_over_r": t["x_over_r"], "pcu_kw": t["derived_rated_load_loss_kw"], "pfe_kw": 0.0, "i0_percent": 0.0,
            "vector_group": t["vector_group"], "hv_connection": sc.get("hv_connection", NA), "lv_connection": sc.get("lv_connection", NA),
            "phase_shift_degree": t["shift_degree"], "uk0_percent": sc.get("z0_percent_export", NA),
            "zero_sequence_placeholder": bool(sc.get("is_high_impedance_placeholder", False)),
            "oltc": oltc, "tap_side": changer["side"] if oltc else NA, "tap_neutral": 0 if oltc else NA,
            "tap_min": -changer["steps_each_side"] if oltc else NA, "tap_max": changer["steps_each_side"] if oltc else NA,
            "tap_step_percent": changer["step_percent"] if oltc else NA,
            "oltc_controlled_bus": t["lv_bus"] if oltc and tap["controlled"] == "lv_bus_voltage" else NA,
            "oltc_target_vm_pu": tap["target_vm_pu"] if oltc else NA, "oltc_deadband_pu": tap["deadband_pu"] if oltc else NA,
            "oltc_parallel": tap["parallel"] if oltc else NA,
            "oltc_blocked_when": "10kV_formed_by_generator" if oltc and tap["block_when_10kv_formed_by_generator"] else NA,
            "assumed": _join(assumed),
        })
    return cols, rows


def static_generator_table(inp: Inputs) -> Table:
    cols = ["sgen_id", "pf_name", "name", "kind", "bus", "switch", "sn_mva", "p_max_mw", "p_min_mw", "q_min_mvar", "q_max_mvar",
            "cos_phi_default", "k_sc_pu", "sc_duration_s", "sc_x_over_r", "sc_min_voltage_pu", "sc_model", "sc_contribution_factor",
            "island_role", "island_voltage_target_pu", "island_q_sharing", "grid_q_control", "droop_percent", "efficiency_percent",
            "dc_side", "assumed"]
    cfg = inp.config
    droop = float(cfg["droop"]["droop_percent"]["default"])
    rows = []
    for c in inp.data["converters"]:
        sc = c["sc_reference"]
        bess = c["kind"] == "bess"
        rows.append({
            "sgen_id": c["id"], "pf_name": c["id"], "name": c["name"], "kind": c["kind"], "bus": c["ac_bus"], "switch": NA,
            "sn_mva": c["sn_mva"], "p_max_mw": c["sn_mva"], "p_min_mw": -c["sn_mva"] if bess else 0.0,
            "q_min_mvar": _num(c["q_min_mvar_source"]) if bess else 0.0, "q_max_mvar": _num(c["q_max_mvar_source"]) if bess else 0.0,
            "cos_phi_default": cfg["solve"]["converter_cos_phi"], "k_sc_pu": sc["current_multiple_pu"], "sc_duration_s": sc["duration_s"],
            "sc_x_over_r": sc["source_x_over_r"], "sc_min_voltage_pu": sc["source_min_voltage_pu"],
            "sc_model": "current_source_k_times_in", "sc_contribution_factor": cfg["converter_short_circuit"]["contribution_factor"],
            "island_role": "grid_forming" if bess else "pq",
            "island_voltage_target_pu": cfg["controls"]["island_bess_regulation"]["target_vm_pu"] if bess else NA,
            "island_q_sharing": cfg["controls"]["island_bess_regulation"]["sharing"] if bess else NA,
            "grid_q_control": cfg["controls"]["grid_bess"] if bess else "cos_phi_1",
            "droop_percent": droop if bess else NA, "efficiency_percent": c["efficiency_percent"], "dc_side": "not_modelled",
            "assumed": _join([
                "k_sc_pu: 源数据限流倍数，持续 0.2 s，控制未验证（框架 7.1）",
                "sc_model: 短路一律按电流源，引擎为 k·In 与电压源按幅值相加（框架 7.1 v1.4），PowerFactory 为相量叠加",
                *(["p_min/p_max = ±Sn: 配置 droop.p_limits（network.json 无有功限值）",
                    "离网控制: 所在段 35 kV 母线 1.00 p.u.，按额定容量分担无功（框架 6.1，2026-12-08 确认）",
                    "并网无功: 补 PCC 功率因数到 0.95，只发不吸，上限 5.04 Mvar（框架 6.1）",
                    "droop_percent 4: 框架 6.1（v1.7），2026-12-08 确认"] if bess else
                  ["光伏: cosφ = 1（配置 solve.converter_cos_phi），无功限值源数据为空"]),
                "dc_side: 直流侧不建模（框架 2），交流侧静止发电机",
            ]),
        })
    return cols, rows


def synchronous_table(inp: Inputs) -> Table:
    cols = ["gen_id", "pf_name", "name", "bus", "switch", "sn_mva", "vn_kv", "cos_phi", "p_max_mw", "p_min_mw", "xdss_pu", "rdss_pu",
            "xd_transient_pu", "x0_pu", "x2_pu", "neutral_earthing", "neutral_resistance_ohm_source", "island_role", "droop_percent",
            "vm_setpoint_pu", "parallel_operation", "assumed"]
    cfg = inp.config
    switch_of = {eq.id: eq.switch for eq in inp.network.of_kind("generator")}
    rows = []
    for g in inp.data["generators"]:
        rows.append({
            "gen_id": g["id"], "pf_name": g["id"], "name": g["name"], "bus": g["bus"], "switch": switch_of.get(g["id"]) or NA,
            "sn_mva": g["sn_mva"], "vn_kv": g["vn_kv"], "cos_phi": g["cos_phi"], "p_max_mw": g["sn_mva"] * g["cos_phi"], "p_min_mw": 0.0,
            "xdss_pu": g["xdss_pu"], "rdss_pu": g["rdss_pu"], "xd_transient_pu": g["xd_transient_pu"], "x0_pu": g["x0_machine_pu"],
            "x2_pu": _num(g["x2_machine_pu"]), "neutral_earthing": cfg["grounding"]["generator_neutral"],
            "neutral_resistance_ohm_source": g["neutral_resistance_ohm"], "island_role": "reference_if_no_bess_else_droop",
            "droop_percent": float(cfg["droop"]["droop_percent"]["default"]), "vm_setpoint_pu": g["vm_pu_source"],
            "parallel_operation": "forbidden" if cfg["interlocks"]["forbid_parallel_generators"] else "allowed",
            "assumed": _join([
                "vn_kv 10.5、xdss_pu 0.18: cases 研究用更正（订货要求 x″d ≥ 0.18，非设备资料；框架 7.1 v1.5）",
                "neutral_earthing isolated: 框架 7.4 第 3 条（源数据 YG 15 Ω）",
                "p_min/p_max = 0 至 Sn·cosφ: 配置 droop.p_limits",
                "x2_pu: 源数据无（NA）",
                "parallel_operation: 两台柴发不并列（2026-12-08 确认）",
            ]),
        })
    return cols, rows


def external_grid_table(inp: Inputs) -> Table:
    cols = ["grid_id", "pf_name", "name", "bus", "pcc_bus", "pcc_switch", "vm_pu", "va_degree", "s_sc_max_mva", "s_sc_min_mva",
            "x_over_r_max", "x_over_r_min", "c_max", "c_min", "zero_sequence", "assumed"]
    rows = []
    for g in inp.data["external_grids"]:
        rows.append({
            "grid_id": g["id"], "pf_name": g["id"], "name": g["name"], "bus": g["bus"], "pcc_bus": g["pcc_bus"], "pcc_switch": g["switch_id"],
            "vm_pu": g["default_vm_pu"], "va_degree": g["default_va_degree"], "s_sc_max_mva": g["s_sc_max_mva"], "s_sc_min_mva": g["s_sc_min_mva"],
            "x_over_r_max": g["x_over_r_max"], "x_over_r_min": g["x_over_r_min"], "c_max": 1.1, "c_min": 1.0, "zero_sequence": "open",
            "assumed": _join([
                "全部参数: 初步研究假设值（parameter_status = assumed_for_preliminary_study，方案 C）",
                "c_max 1.1、c_min 1.0: IEC 60909-0:2016 表 1（>1 kV）",
                "zero_sequence open: 框架 7.4 第 7 条（上级为不接地系统，待电网侧核实）",
            ]),
        })
    return cols, rows


def load_table(inp: Inputs) -> Table:
    cols = ["load_id", "pf_name", "name", "bus", "switch", "p_rated_mw", "q_rated_mvar", "cos_phi", "model", "importance", "assumed"]
    switch_of = {eq.id: eq.switch for eq in inp.network.of_kind("load")}
    rows = []
    for ld in inp.data["loads"]:
        rows.append({
            "load_id": ld["id"], "pf_name": ld["id"], "name": ld["name"], "bus": ld["bus"], "switch": switch_of.get(ld["id"]) or NA,
            "p_rated_mw": ld["p_mw"], "q_rated_mvar": ld["q_mvar"], "cos_phi": ld["p_mw"] / math.hypot(ld["p_mw"], ld["q_mvar"]),
            "model": "constant_pq", "importance": ld["label_importance"],
            "assumed": "Q: 按额定 Q/P 比随有功缩放（配置 solve.load_q = network_pq_ratio）",
        })
    return cols, rows


def motor_table(inp: Inputs) -> Table:
    cols = ["motor_id", "pf_name", "name", "bus", "switch", "pn_mech_mw", "vn_kv", "efficiency_percent", "cos_phi", "p_el_rated_mw",
            "s_rated_mva", "lrc_pu", "r_over_x", "x_lr_pu", "start_cos_phi", "load_flow_model", "assumed"]
    switch_of = {eq.id: eq.switch for eq in inp.network.of_kind("motor")}
    rows = []
    for m in inp.data["motors"]:
        p_el = m["pn_mech_mw"] / (m["efficiency_percent"] / 100.0)
        rows.append({
            "motor_id": m["id"], "pf_name": m["id"], "name": m["name"], "bus": m["bus"], "switch": switch_of.get(m["id"]) or NA,
            "pn_mech_mw": m["pn_mech_mw"], "vn_kv": m["vn_kv"], "efficiency_percent": m["efficiency_percent"], "cos_phi": m["cos_phi"],
            "p_el_rated_mw": p_el, "s_rated_mva": p_el / m["cos_phi"], "lrc_pu": m["lrc_pu"], "r_over_x": m["rx"],
            "x_lr_pu": m["sc_reference"]["x_lr_pu"], "start_cos_phi": inp.config["motor_start"]["power_factor"],
            "load_flow_model": "pq_at_rated_cos_phi",
            "assumed": _join(["潮流: 按电功率、额定 cosφ 的恒功率（引擎 pandapower motor 元件）",
                              "start_cos_phi 0.2: 配置 motor_start（框架 6.5）"]),
        })
    return cols, rows


def shunt_table(inp: Inputs) -> Table:
    cols = ["cap_id", "pf_name", "name", "bus", "switch", "q_rated_mvar", "vn_kv", "steps", "control_grid", "control_island", "assumed"]
    switch_of = {eq.id: eq.switch for eq in inp.network.of_kind("capacitor")}
    cc = inp.config["capacitor_control"]
    rows = []
    for c in inp.data["capacitors"]:
        rows.append({
            "cap_id": c["id"], "pf_name": c["id"], "name": c["name"], "bus": c["bus"], "switch": switch_of.get(c["id"]) or NA,
            "q_rated_mvar": c["q_mvar_injected"], "vn_kv": c["vn_kv"], "steps": 1, "control_grid": cc["grid_connected"],
            "control_island": cc["island"],
            "assumed": "投切规则: 框架 6.2（并网按 PCC 功率因数 0.95、最低电压母线先投；离网枚举使储能无功最小），不是 PowerFactory 的算法",
        })
    return cols, rows


def earthing_table(inp: Inputs) -> Table:
    cols = ["zig_id", "pf_name", "name", "bus", "switch", "vn_kv", "x0_ohm", "neutral_resistance_ohm", "neutral_reactance_ohm",
            "seq0_total_r_ohm", "seq0_total_x_ohm", "interlock_grid", "interlock_island", "assumed"]
    switch_of = {eq.id: eq.switch for eq in inp.network.of_kind("earthing_transformer")}
    g = inp.config["grounding"]
    rows = []
    for z in inp.data["grounding_transformers"]:
        rows.append({
            "zig_id": z["id"], "pf_name": z["id"], "name": z["name"], "bus": z["bus"], "switch": switch_of.get(z["id"]) or NA,
            "vn_kv": z["vn_kv"], "x0_ohm": z["x0_ohm"], "neutral_resistance_ohm": z["neutral_resistance_ohm"],
            "neutral_reactance_ohm": z["neutral_reactance_ohm"], "seq0_total_r_ohm": z["source_seq0_total_r_ohm"],
            "seq0_total_x_ohm": z["source_seq0_total_x_ohm"], "interlock_grid": g["interlock"]["grid_connected"],
            "interlock_island": g["interlock"]["island"],
            "assumed": _join(["接地方式未经确认（actual_grounding_confirmed = false）",
                              "联锁: 框架 7.4 第 1 条，并网全部退出、离网每岛一台（取编号小者）"]),
        })
    return cols, rows


def switch_table(inp: Inputs) -> Table:
    cols = ["switch_id", "pf_name", "name", "kind", "role", "bus", "other_bus", "element", "default_closed", "assumed"]
    ties = set(inp.config["topology"]["ties"].values())
    pcc = set(inp.config["topology"]["pcc_switches"].values())
    added = set(inp.data["topology_variant"]["added_switches"])
    rows = []
    for s in inp.data["switches"]:
        sid = s["id"]
        element = s.get("element_id")
        if sid in ties:
            role = "bus_tie"
        elif sid in pcc:
            role = "pcc"
        elif sid in added:
            role = "main_transformer_side"
        elif element and element.startswith("ZIG"):
            role = "earthing_transformer"
        elif element and element.startswith("GEN"):
            role = "generator"
        else:
            role = "feeder"
        rows.append({
            "switch_id": sid, "pf_name": sid, "name": s["name"], "kind": s["kind"], "role": role, "bus": s["bus"],
            "other_bus": s.get("other_bus") or NA, "element": element or NA, "default_closed": bool(s["default_closed"]),
            "assumed": "研究用更正：主变两侧断路器，母本中没有（用于负荷站单独成岛）" if sid in added else
                       ("开关编号未与源图纸确认（source_number_confirmed = false）" if s.get("source_number_confirmed") is False else "-"),
        })
    return cols, rows


BUILD_TABLES = {
    "bus": bus_table, "line": line_table, "transformer": transformer_table, "static_generator": static_generator_table,
    "synchronous_machine": synchronous_table, "external_grid": external_grid_table, "load": load_table, "motor": motor_table,
    "shunt": shunt_table, "earthing_transformer": earthing_table, "switch": switch_table,
}


def checklist(inp: Inputs, built: Mapping[str, Table]) -> Table:
    """What the built PowerFactory model must show, to tick off by hand."""
    cols = ["group", "item", "expected", "unit"]
    rows: list[dict[str, Any]] = []
    for name, (_, items) in built.items():
        rows.append({"group": "元件数量", "item": name, "expected": len(items), "unit": "个"})
    levels: dict[float, int] = {}
    for b in built["bus"][1]:
        levels[b["vn_kv"]] = levels.get(b["vn_kv"], 0) + 1
    for vn in sorted(levels, reverse=True):
        rows.append({"group": "各电压等级母线数", "item": f"{vn:g} kV", "expected": levels[vn], "unit": "条"})
    loads = built["load"][1]
    rows.append({"group": "负荷与电源总量", "item": "负荷额定有功合计", "expected": sum(r["p_rated_mw"] for r in loads), "unit": "MW"})
    rows.append({"group": "负荷与电源总量", "item": "负荷额定无功合计", "expected": sum(r["q_rated_mvar"] for r in loads), "unit": "Mvar"})
    rows.append({"group": "负荷与电源总量", "item": "电动机额定电功率合计", "expected": sum(r["p_el_rated_mw"] for r in built["motor"][1]), "unit": "MW"})
    for kind in ("bess", "pv"):
        rows.append({"group": "负荷与电源总量", "item": f"变流器额定容量合计（{kind}）",
                     "expected": sum(r["sn_mva"] for r in built["static_generator"][1] if r["kind"] == kind), "unit": "MVA"})
    rows.append({"group": "负荷与电源总量", "item": "柴发额定容量合计", "expected": sum(r["sn_mva"] for r in built["synchronous_machine"][1]), "unit": "MVA"})
    rows.append({"group": "负荷与电源总量", "item": "电容器额定容量合计", "expected": sum(r["q_rated_mvar"] for r in built["shunt"][1]), "unit": "Mvar"})
    rows.append({"group": "负荷与电源总量", "item": "光伏阵列峰值功率合计（直流侧，不建模，仅核对）",
                 "expected": sum(a["p_peak_mwp"] for a in inp.data["pv_arrays"]), "unit": "MWp"})
    for t in built["transformer"][1]:
        rows.append({"group": "变压器变比与接线组别", "item": t["tr_id"],
                     "expected": f"{t['vn_hv_kv']:g}/{t['vn_lv_kv']:g} kV {t['vector_group']} {t['sn_mva']:g} MVA"
                                 + (f" OLTC {t['tap_min']}..{t['tap_max']}×{t['tap_step_percent']:g}% {t['tap_side']}" if t["oltc"] else ""),
                     "unit": "-"})
    return cols, rows


# ---------------------------------------------------------------- modes, contingencies

def _gen_switches(inp: Inputs) -> set[str]:
    return {eq.switch for eq in inp.network.of_kind("generator") if eq.switch}


def switch_ids(inp: Inputs) -> list[str]:
    return [s["id"] for s in inp.data["switches"]]


def mode_table(inp: Inputs) -> Table:
    """The switch positions of each mode of the cover, with everything in service, after the interlocks.

    Generator breakers follow the dispatch (framework 7.4; topology.analyse):
    the table gives them open, as with a dispatch that runs no generator.
    """
    sids = switch_ids(inp)
    cols = ["mode_id", "pcc", "base_of", "preferred_for", "n_islands", "references", "earthing_in_service", *sids, "generator_breakers"]
    rows = []
    for c in inp.cover:
        mode = inp.modes[c["mode"]]
        state = inp.network.initial_state(mode.switches, config=inp.config)
        topo = analyse(inp.network, state.switches, {}, NO_EVENT, inp.config)
        if topo.violations:
            raise ValueError(f"{mode.id} is not legal with everything in service: {topo.violations}")
        preferred = sorted({f"{r['availability']}/{r['event']}" for r in inp.criteria_table if r["mode"] == mode.id and r["order"] == "首选"})
        rows.append({
            "mode_id": mode.id, "pcc": mode.pcc, "base_of": c["base_of"] or "-", "preferred_for": ";".join(preferred) or "-",
            "n_islands": sum(i.energized for i in topo.islands),
            "references": ";".join(i.reference[1] for i in topo.islands if i.reference),
            "earthing_in_service": ";".join(z for i in topo.islands for z in i.earthing_in_service) or "-",
            **{sid: bool(topo.switches[sid]) for sid in sids},
            "generator_breakers": "follow_dispatch",
        })
    return cols, rows


def supplementary_events(inp: Inputs) -> list[tuple[Contingency, str, str]]:
    """Framework-external contingencies, recorded only: each collector line and each unit transformer out."""
    out = []
    for ln in inp.data["lines"]:
        if ln["id"] not in inp.config["topology"]["station_lines"]:
            out.append((Contingency(f"SUP_OUT_{ln['id']}", "补充-集电线路", frozenset({ln["id"]})), "line", ln["id"]))
    for t in inp.data["transformers"]:
        if t["id"] not in inp.config["topology"]["main_transformers"]:
            out.append((Contingency(f"SUP_OUT_{t['id']}", "补充-箱变", frozenset({t["id"]})), "transformer", t["id"]))
    return out


def contingency_table(inp: Inputs) -> Table:
    cols = ["event_id", "set", "category", "kind", "elements", "dead_bus", "breakers_tripped_at_fault", "basis"]
    rows = []
    at_bus: dict[str, list[str]] = {}
    for s in inp.data["switches"]:
        for b in (s["bus"], s.get("other_bus")):
            if b:
                at_bus.setdefault(b, []).append(s["id"])
    for r in inp.event_rows:
        rows.append({
            "event_id": r["event_id"], "set": "formal", "category": r["category"], "kind": r["kind"],
            "elements": r["elements"].replace(";", " ") or "-", "dead_bus": r["dead_bus"] or "-",
            "breakers_tripped_at_fault": " ".join(sorted(at_bus.get(r["dead_bus"], []))) or "-",
            "basis": "cases n1.csv（框架 4.1，11 个事故）",
        })
    for ev, kind, element in supplementary_events(inp):
        rows.append({
            "event_id": ev.id, "set": "supplementary", "category": ev.category, "kind": kind, "elements": element, "dead_bus": "-",
            "breakers_tripped_at_fault": "-",
            "basis": "框架外补充，只记录不判定；PowerFactory 预想事故分析可自动生成同类元件 N-1",
        })
    return cols, rows


def events_all(inp: Inputs) -> list[Contingency]:
    return [*inp.events, *(ev for ev, _, _ in supplementary_events(inp))]


def post_action_table(inp: Inputs) -> Table:
    """The automatic actions after each event in each mode of the cover, as the engine's topology applies them.

    Dispatch: no generator running before the event (the generator that an
    island needs is started by the event). Actions are listed in the order
    the framework applies them: breakers at the faulted bus trip, the load
    station separates, references start, earthing transformers follow the
    interlock.
    """
    cols = ["event_id", "mode_id", "step", "action", "switch", "reason", "basis", "allowed", "violations", "islands_after",
            "references_after", "earthing_after", "separated", "intentionally_dead"]
    rows = []
    gens = _gen_switches(inp)
    for ev in events_all(inp):
        for c in inp.cover:
            mode = inp.modes[c["mode"]]
            state = inp.network.initial_state(mode.switches, config=inp.config)
            before = analyse(inp.network, state.switches, {}, NO_EVENT, inp.config).switches
            topo = analyse(inp.network, state.switches, {}, ev, inp.config)
            common = {
                "event_id": ev.id, "mode_id": mode.id, "allowed": not topo.violations, "violations": ";".join(topo.violations) or "-",
                "islands_after": sum(i.energized for i in topo.islands),
                "references_after": ";".join(i.reference[1] for i in topo.islands if i.reference) or "-",
                "earthing_after": ";".join(z for i in topo.islands for z in i.earthing_in_service) or "-",
                "separated": ";".join(topo.separated) or "-", "intentionally_dead": ";".join(sorted(topo.intentionally_dead)) or "-",
            }
            actions = []
            for sid in switch_ids(inp):
                if before[sid] == topo.switches[sid]:
                    continue
                item = next(s for s in inp.data["switches"] if s["id"] == sid)
                if ev.dead_buses and (item["bus"] in ev.dead_buses or item.get("other_bus") in ev.dead_buses):
                    reason, basis, order = "BUS_FAULT_TRIP", "框架 4.2：故障母线上全部断路器跳开", 1
                elif any(sid in inp.network.separation_switches.get(t, ()) for t in topo.separated):
                    reason, basis, order = "STATION_SEPARATION", "框架 7.4 第 5 条：负荷站单独成岛断开主变两侧", 2
                elif sid in gens:
                    reason, basis, order = "GENERATOR_START", "topology：岛内无外网、无储能时起动柴发作平衡源", 3
                elif item.get("element_id", "").startswith("ZIG"):
                    reason, basis, order = "EARTHING_INTERLOCK", "框架 7.4 第 1 条：并网全部退出、离网每岛一台", 4
                else:
                    reason, basis, order = "OTHER", "-", 5
                actions.append((order, sid, "close" if topo.switches[sid] else "open", reason, basis))
            if ev.outages:
                actions.insert(0, (0, " ".join(sorted(ev.outages)), "out_of_service", "OUTAGE", "事故本身"))
            if not actions:
                actions = [(9, "-", "none", "NONE", "-")]
            for step, (order, sid, action, reason, basis) in enumerate(sorted(actions), start=1):
                rows.append({**common, "step": step, "action": action, "switch": sid, "reason": reason, "basis": basis})
    return cols, rows


# ---------------------------------------------------------------- sections, hourly, limits

ELEMENTS = ["PV_A", "PV_B", "PV_C", "PV_D", "BESS_A", "BESS_B", "BESS_C", "BESS_D", "GEN_A", "GEN_B", "GRID_35_MINE", "GRID_35_NEW",
            "LOAD_I_IMPORTANT", "LOAD_II_IMPORTANT", "LOAD_I_GENERAL", "LOAD_II_GENERAL", "MOTOR_I", "MOTOR_II"]


def section_table(inp: Inputs) -> Table:
    base = inp.sections_root / "projects" / "tr4" / "out"
    p = {r["section_id"]: r for r in read_rows(base / "tr4_element_P.csv")}
    meta = {r["section_id"]: r for r in read_rows(base / "tr4_sections.csv")}
    cols = ["section_id", "kind", "group", "hour", "state", "availability_matched", "weight_h", "criteria", "operation_state",
            *[f"{e}_p_mw" for e in ELEMENTS]]
    rows = []
    for sid, row in p.items():
        m = meta[sid]
        rows.append({
            "section_id": sid, "kind": row["kind"], "group": row["group"], "hour": int(row["hour_used"]), "state": row["state"],
            "availability_matched": "BOTH;MINE_ONLY;NEW_ONLY" if row["state"] in inp.config["scenario"]["grid_connected_states"] else "NONE",
            "weight_h": float(m["weight_h"]), "criteria": m["criteria"] or "-", "operation_state": row["operation_state"],
            **{f"{e}_p_mw": float(row[e]) for e in ELEMENTS},
        })
    return cols, rows


LIMIT_COLS = ["criterion", "applies_to", "condition", "lower", "upper", "unit", "judged", "config_key", "basis"]


def limit_table(inp: Inputs) -> Table:
    cfg = inp.config
    rows = []

    def add(criterion, applies_to, condition, lower, upper, unit, judged, key, basis):
        rows.append({"criterion": criterion, "applies_to": applies_to, "condition": condition, "lower": NA if lower is None else lower,
                     "upper": NA if upper is None else upper, "unit": unit, "judged": judged, "config_key": key, "basis": basis})

    v = cfg["voltage"]
    for tier, cond in (("normal", "无事故且断面与外网状态匹配"), ("post_contingency", "有事故或事故后未再调度")):
        for lvl, band in v[tier].items():
            add("voltage", f"{lvl} kV 场站主母线（BUS_NEW_35*、BUS_LOAD_35*、BUS_LOAD_10*）", cond, 1 + band["lower"], 1 + band["upper"],
                "p.u.", True, f"voltage.{tier}.{lvl}", v["basis"])
    for lvl, band in v["motor_start"].items():
        add("motor_start_voltage", f"{lvl} kV 母线", "电动机起动期间", 1 + band["lower"], None, "p.u.", True, f"voltage.motor_start.{lvl}", "框架 6.5")
    ld = cfg["loading"]
    add("line_loading", "全部线路", "任何", None, ld["line_max_percent"], "%", True, "loading.line_max_percent", ld["basis"])
    add("trafo_loading", "全部变压器", "无事故", None, ld["trafo_max_percent"], "%", True, "loading.trafo_max_percent", ld["basis"])
    pc = ld["trafo_post_contingency"]
    add("trafo_loading", " ".join(pc["transformers"]), "有事故（元件 N-1 或母线故障）", None, pc["max_percent"], "%", True,
        "loading.trafo_post_contingency.max_percent", pc["basis"])
    s = cfg["short_circuit"]
    for lvl in s["ik_max_ka"]:
        add("short_circuit", f"{lvl} kV 母线", "Ik″ max（IEC 60909-0:2016）", None, s["ik_max_ka"][lvl], "kA", True, f"short_circuit.ik_max_ka.{lvl}", s["basis"])
        add("peak_current", f"{lvl} kV 母线", "ip（κ 方法 C）", None, s["ip_max_ka"][lvl], "kA", True, f"short_circuit.ip_max_ka.{lvl}", s["ip_max_note"])
    sc_rule = cfg["source_capacity"]
    for kind, pct in sc_rule["max_percent_of_sn"].items():
        add("source_capacity", kind, "并网、离网", None, pct, "% of Sn", True, f"source_capacity.max_percent_of_sn.{kind}", sc_rule["basis"])
    cs = cfg["capacitor_step"]
    add("capacitor_step", "35 kV、10 kV 母线", "单组投切，并网加外网修正", -cs["max_abs_dv_pu"], cs["max_abs_dv_pu"], "p.u.", True,
        "capacitor_step.max_abs_dv_pu", cs["basis"])
    pf = cfg["pcc_power_factor_min"]
    add("pcc_power_factor", "PCC（吸收无功）", "并网有解", pf["value"], None, "cos φ", pf["judged"], "pcc_power_factor_min.value", pf["basis"])
    g = cfg["grounding"]
    add("grounding", "35 kV 带电电气岛", "并网", None, g["grid_connected_max_in_service"], "台接地变", True, "grounding.grid_connected_max_in_service", g["basis"])
    add("grounding", "35 kV 带电电气岛", "离网", g["island_in_service_per_island"], g["island_in_service_per_island"], "台接地变", True,
        "grounding.island_in_service_per_island", g["basis"])
    add("supply", " ".join(cfg["supply"]["critical_loads"]), "不在故障母线上", 1, None, "供电（1 = 带电）", True, "supply.critical_loads", "框架 5.1")
    add("interlock", "方式 × 事故后网络", "并网分岛、离网死岛、电磁环网、经 10 kV 转供 35 kV、柴发并列", None, 0, "条违反", True, "interlocks",
        cfg["interlocks"]["basis"])
    tap = cfg["tap_control"]
    add("oltc_range", " ".join(tap["transformers"]), "主变档位", -tap["steps_each_side"], tap["steps_each_side"], "档", False, "tap_control.steps_each_side",
        "框架 6.3（控制范围，不是判据）")
    return LIMIT_COLS, rows


def motor_start_table(inp: Inputs) -> Table:
    """The 8 states before a motor start of step 2 (framework 4.4): the motor at 0, the others as in the base section."""
    rows_in = read_rows(inp.sections_root / "projects" / "tr4" / "out" / "tr4_motor_start.csv")
    cols = ["state_id", "base_section", "motor", "state", "availability_matched", "motor_p_after_mw", "balanced_by", *[f"{e}_p_mw" for e in ELEMENTS]]
    rows = []
    for r in rows_in:
        rows.append({
            "state_id": r["section_id"], "base_section": r["base_section"], "motor": r["motor_started"], "state": r["state"],
            "availability_matched": "BOTH;MINE_ONLY;NEW_ONLY" if r["state"] in inp.config["scenario"]["grid_connected_states"] else "NONE",
            "motor_p_after_mw": float(r["motor_P_after_MW"]), "balanced_by": r["balanced_by"].replace(";", " "),
            **{f"{e}_p_mw": float(r[e]) for e in ELEMENTS},
        })
    return cols, rows


def sc_choice_table(inp: Inputs) -> Table:
    """The sources in service for Ik max / Ik min of each mode after each formal event (framework 4.3, sc.ik_max/ik_min).

    Grid connected: generators out. Off grid: one generator per island; every
    choice is a separate calculation and each bus keeps its largest (Ik max)
    or smallest (Ik min) current. Converters all in service; motors in for
    the maximum and out for the minimum.
    """
    import itertools

    from .. import sc as sc_module

    cols = ["mode_id", "event_id", "case", "choice", "generators_in_service", "converters", "motors", "grid_s_sc_mva", "allowed"]
    rows = []
    for c in inp.cover:
        mode = inp.modes[c["mode"]]
        state = inp.network.initial_state(mode.switches, config=inp.config)
        for ev in inp.events:
            for case, rule in (("max", inp.config["short_circuit"]["sources"]), ("min", inp.config["short_circuit"]["min"]["sources"])):
                dispatch = sc_module._dispatch(inp.network, mode.pcc, rule)
                topo = analyse(inp.network, state.switches, dispatch, ev, inp.config)
                gens_rule = rule["generators_island" if mode.pcc == "ISLAND" else "generators_grid_connected"]
                base = {"mode_id": mode.id, "event_id": ev.id, "case": case, "converters": rule["converters"], "motors": rule["motors"],
                        "grid_s_sc_mva": rule["grid"] if isinstance(rule["grid"], (int, float)) else rule["grid"], "allowed": not topo.violations}
                if topo.violations:
                    rows.append({**base, "choice": 0, "generators_in_service": "-"})
                    continue
                if gens_rule != sc_module.ONE_PER_ISLAND:
                    on = [g.id for g in inp.network.of_kind("generator") if dispatch.get(g.id)]
                    rows.append({**base, "choice": 1, "generators_in_service": " ".join(on) or "-"})
                    continue
                dead = set(ev.dead_buses)
                choices = [[g for g in i.generators if inp.network.equipment[g].bus not in dead] for i in topo.islands]
                for n, chosen in enumerate(itertools.product(*[x for x in choices if x]), start=1):
                    rows.append({**base, "choice": n, "generators_in_service": " ".join(chosen) or "-"})
    return cols, rows
