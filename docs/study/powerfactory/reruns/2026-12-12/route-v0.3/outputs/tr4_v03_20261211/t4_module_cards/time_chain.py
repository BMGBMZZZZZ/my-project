"""T4 two-module protection time and source-isolation budgets.

Run after the complete T1 matrices and T2 settings have been produced.
The nominal study delays are intentionally kept distinct from PF relay
read-back and from any measured PCS voltage-time response.
"""
import argparse
import cmath
import csv
import hashlib
import json
import math
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
FEEDERS = ("LOAD_I_IMPORTANT", "LOAD_I_GENERAL")
OFFLINE = ("k4_island_feeders.csv", "k4_island_station_line.csv")
PF_INPUT = "t1_pf_faults.csv"
ZONES = {
    "grid": {"name": "区1 并网", "grading_s": .30},
    "island": {"name": "区2 孤岛", "grading_s": .20},
}
OPEN_S, FAILURE_S, BUS_DIFF_S, LINE_DIFF_S, PCS_S = .06, .25, .03, .03, 2.
CURRENT_NEAR_SENSITIVITY, CURRENT_PRIMARY_SENSITIVITY = 1.3, 1.5

FEEDER = "10 kV 负荷馈线"
STATION = "35 kV 站间Ⅰ回"
SOURCE_FIELDS = (
    "mode", "section", "event", "method", "pcs_limit_pu", "bess_count",
    "neg_strategy", "location", "fault", "fault_r_ohm",
)


def finite(row, key):
    item = row.get(key)
    if item in ("", None, "NA", "-"):
        return None
    val = float(item)
    return val if math.isfinite(val) else None


def amps(row, key):
    item = finite(row, key)
    return None if item is None else 1000. * item


def minimum(values):
    values = tuple(values)
    return min(values) if values and None not in values else None


def join(keys):
    return "、".join(keys)


def current_setting(settings, key="pickup_a", study_key="study_pickup_a"):
    value = finite(settings, key)
    if value is not None:
        return value, "T2 候选定值"
    value = finite(settings, study_key)
    return value, "T2 研究对照值" if value is not None else "无共同定值"


def by_phase(row, endpoint, ph):
    mag = amps(row, endpoint + "_i" + ph + "_ka")
    angle = finite(row, endpoint + "_ang" + ph + "_deg")
    if mag is None or angle is None:
        return None
    return cmath.rect(mag, math.radians(angle))


def differential(row, offline):
    if offline:
        return [
            (amps(row, f"diff_i_{ph}_ka"), amps(row, f"rest_i_{ph}_ka"))
            for ph in "abc"
        ]
    pairs = [
        (by_phase(row, "station_new", ph), by_phase(row, "station_load", ph))
        for ph in ("A" if row["fault"] == "3PH" else "ABC")
    ]
    return [(abs(left + right), (abs(left) + abs(right)) / 2)
            for left, right in pairs if left is not None and right is not None]


def normalize(row, invoked_file, lineno):
    offline = invoked_file in OFFLINE
    island = row["mode"].removeprefix("T4-") == "M21"
    mode = row["mode"].removeprefix("T4-")
    method = row.get("method") or "K4"
    location = row["location"]
    if offline and invoked_file == OFFLINE[0]:
        location = "LOAD_I_" + row["feeder"]
    section_fault = location in FEEDERS
    if offline and not section_fault and location.startswith("LINE_I_"):
        location = f"{int(location.rsplit('_', 1)[-1]) / 100:.2f}"
    zone = row.get("zone") or ("feeder" if section_fault else "")
    cap = finite(row, "pcs_limit") if not offline else finite(row, "pcs_limit_pu")
    row_valid = row["valid"] == "1"
    quality = "有效"
    if not row_valid:
        quality = "源短路结果无效"
    elif offline and row["neg_strategy"] == "suppress":
        quality = "负序抑制对照，非基准"
    elif offline and row.get("prefault_pq_inside_nameplate") == "0":
        quality = "故障前功率越界，敏感性"
    elif offline and row["bess_count"] == "1" and row.get("prefault_q_inside_fixed_limit") == "0":
        quality = "单机仅在 S 圆无功能力下静态成立"
    elif island and not offline and row["fault"] != "3PH":
        quality = "PF 原生不对称模型对照，按 K4 判限流"
    elif island and not offline and row.get("ldf_valid") != "1":
        quality = "故障前潮流无效"
    elif island and not offline and any(
        finite(row, "BESS_" + s + "_i_max_pu") is not None
        and finite(row, "BESS_" + s + "_i_max_pu") > cap + .01 for s in "ABCD"
    ):
        quality = "原生相电流超过限流档，对照"
    elif island and not offline and finite(row, "max_bess_prefault_pu") is not None and finite(row, "max_bess_prefault_pu") > 1.:
        quality = "故障前视在功率越界，敏感性"

    native_control_problem = row.get("_prefault_control_problem")
    if native_control_problem:
        quality = "故障前电压控制异常，仅敏感性"

    umin = (finite(row, "local_u_min_ll_pu") if offline else
            minimum(finite(row, "LOAD10_I_u" + ph + "_pu") for ph in ("AB", "BC", "CA")))
    u1 = finite(row, "local_u1_pu" if offline else "LOAD10_I_u1_pu")
    u2 = finite(row, "local_u2_pu" if offline else "LOAD10_I_u2_pu")
    source_pcs_u1_min = (finite(row, "v1_bess_pu") if offline else
                        min((v for s in "ABCD" if (v := finite(row, f"BESS_{s}_u1_pu")) is not None), default=None))
    point = dict(
        source_file=invoked_file, source_line=lineno, mode=mode, section=row["section"],
        event=row.get("event") or "NONE", method=method, pcs_limit_pu=cap,
        bess_count=int(row["bess_count"]), neg_strategy=row.get("neg_strategy") or ("native" if island else ""),
        location=location, fault=row["fault"], fault_r_ohm=finite(row, "fault_r_ohm") or 0.,
        source_control_check=native_control_problem or "",
        zone="island" if island else "grid", fault_zone=zone, source_quality=quality,
        feeder_amp=(amps(row, "feeder_i_max_ka") if offline else amps(row, location + "_max_ka")) if section_fault else None,
        u_min_ll_pu=umin, u1_pu=u1, u2_pu=u2, pcs_u1_min_pu=source_pcs_u1_min,
        tr_i_a=amps(row, "tr_main_i_lv_i_max_ka" if offline else "tr_I_lv_max_ka"),
        tr_ii_a=amps(row, "tr_main_ii_lv_i_max_ka" if offline else "tr_II_lv_max_ka"),
        tie_a=amps(row, "tie10_current_ka" if offline else "tie10_max_ka"),
        station_new_a=amps(row, "new_end_i_max_ka" if offline else "station_new_max_ka"),
        station_load_a=amps(row, "load_end_i_max_ka" if offline else "station_load_max_ka"),
        phase_diff=differential(row, offline) if not section_fault else [],
    )
    point["point_id"] = "/".join(str(point[key]) if point[key] is not None else "-" for key in SOURCE_FIELDS)
    return point


def numeric_div(num, den):
    if None in (num, den) or den <= 0.:
        return None
    return num / den


def test_feeder(point, setting):
    pickup, basis = current_setting(setting)
    if pickup is None:
        return dict(status="无共同定值", setting_basis=basis, threshold_a=None, current_sensitivity=None)
    sens = numeric_div(point["feeder_amp"], pickup)
    if sens is None:
        status = "电流量测缺失"
    elif sens < 1.:
        status = "不启动"
    elif sens < CURRENT_PRIMARY_SENSITIVITY:
        status = "可启动，主保护灵敏度不足"
    else:
        status = "主保护电流灵敏度满足"
        if setting["principle"].upper() == "VCOC":
            umin, u2 = point["u_min_ll_pu"], point["u2_pu"]
            uv_pickup = finite(setting, "uv_pickup_pu")
            u2_pickup = finite(setting, "u2_pickup_pu")
            uv_pickup = .40 if uv_pickup is None else uv_pickup
            u2_pickup = .07 if u2_pickup is None else u2_pickup
            if (umin is not None and umin <= uv_pickup / 1.3) or (u2 is not None and u2 >= u2_pickup):
                status = "主保护电流及电压判据满足"
            elif umin is None or u2 is None:
                status = "复压元件量测或条件不全"
            elif umin <= uv_pickup:
                status = "低压开放，电压灵敏度不足"
            else:
                status = "复压未开放"
    return dict(status=status, setting_basis=basis, threshold_a=pickup, current_sensitivity=sens)


def test_station(point, setting, phase_study_ok=False):
    pickup, basis = current_setting(setting, "diff_pickup_a", "study_diff_pickup_a")
    slope, rule = finite(setting, "diff_slope"), setting.get("diff_rule", "max")
    phase_diff = [(ix, restraint) for ix, restraint in point["phase_diff"] if ix is not None and restraint is not None]
    ratio, threshold = None, None
    if pickup is None or slope is None:
        outcome = "87L 无全方式共同设置"
    elif len(phase_diff) not in (1, 3):
        outcome = "87L 相量不足"
    else:
        restrained = "T2 研究对照值"
        if point["fault"] != "LG" and phase_study_ok and basis == restrained:
            basis = "T2 相间研究包络候选"
        ct_error = finite(setting, "ct_error") or 0.
        phase_comparison = []
        for diff, restraint in phase_diff:
            if point["fault_zone"] == "internal":
                conservative_diff = max(0., diff - 2. * ct_error * restraint)
                conservative_restraint = (1. + ct_error) * restraint
            else:
                conservative_diff = diff + 2. * ct_error * restraint
                conservative_restraint = (1. - ct_error) * restraint
            bound = pickup + slope * conservative_restraint if rule == "sum" else max(pickup, slope * conservative_restraint)
            phase_comparison.append((conservative_diff / bound, bound))
        ratio, threshold = max(phase_comparison)
        if point["fault_zone"] == "internal":
            if ratio >= CURRENT_PRIMARY_SENSITIVITY:
                outcome = "87L 主保护灵敏度满足"
            elif ratio >= 1.:
                outcome = "87L 可启动，主保护灵敏度不足"
            else:
                outcome = "87L 不启动"
        else:
            outcome = "87L 可靠制动待实测" if ratio < 1. else "87L 区外误动风险"
    return dict(status=outcome, setting_basis=basis, threshold_a=threshold, current_sensitivity=ratio)


def test_directional(point, setting):
    evidence = []
    for end in ("new", "load"):
        key = f"backup_{end}_pickup_a"
        pickup, basis = current_setting(setting, key, "study_" + key)
        sensitivity = numeric_div(point[f"station_{end}_a"], pickup)
        label = "新能源站端" if end == "new" else "负荷站端"
        if pickup is None:
            status = "无共同门槛"
        elif sensitivity is None:
            status = "量测缺失"
        elif sensitivity < 1.:
            status = "不满足电流启动"
        elif sensitivity < CURRENT_NEAR_SENSITIVITY:
            status = "近后备灵敏度不足"
        else:
            status = "电流满足，方向及极化待验"
        evidence.append(f"{label} {status}（{basis}）")
    return "，".join(evidence)


def feeder_outlet(point):
    transfer = point["mode"] in ("M22", "M23")
    if transfer and point["event"] == "OUT_TR_MAIN_I":
        return (
            "10 kV 母联",
            "SW_TIE_LOAD_10",
            point["tie_a"],
            "需同一故障实际母联电流与下级临界动作配对。分母联后Ⅰ段本地电机仍可能短时反馈",
        )
    if transfer:
        return (
            "在运进线与母联（按故障时开关位）",
            "待核运行接线",
            None,
            "转供方式与开关位置不一致，须核开关及本地电源",
        )
    return (
        "Ⅰ号主变低压后备",
        "SW_TR_MAIN_I_LV",
        point["tr_i_a"],
        "需同一故障实测主变低压 CT 电流及下级临界动作。切进线后Ⅰ段本地电机仍可能短时反馈",
    )


def pcs_state(point):
    u1 = point["pcs_u1_min_pu"]
    if u1 is None:
        return "未获得 PCS 端正序电压，无法识别低压计时起点"
    if u1 < .30:
        return "故障静态点低于 0.3 p.u.，持续时间依既有动态证据条件"
    return "故障静态点未见低于 0.3 p.u.，不据此推断全过程复归"


def budget(point, module, case, device, operation_s, breakers, local_sources, pickup, path_status, *, source_cut=False, bf=False,
           upstream_a=None, coordination=""):
    # The extra BF delay begins at the failed relay output. The subsequent
    # 60 ms describes a healthy substitute breaker, and is counted once.
    fail_wait = FAILURE_S if bf and operation_s is not None else 0.
    substitute_command_s = round(operation_s + fail_wait, 6) if operation_s is not None else None
    breaker_s = OPEN_S if operation_s is not None else None
    nominal_clear_s = round(substitute_command_s + breaker_s, 6) if operation_s is not None else None
    pickup_status = pickup.get("status", "")
    scope_ok = point["source_quality"] in ("有效", "单机仅在 S 圆无功能力下静态成立")
    admissible = (source_cut and scope_ok and pickup_status.endswith("灵敏度满足")) or (
        source_cut and scope_ok and pickup_status == "主保护电流及电压判据满足"
    )
    admissible = admissible and not bf and pickup.get("setting_basis") != "T2 研究对照值"
    pcs_u1 = point["pcs_u1_min_pu"]
    conditional = None
    # The 2 s time origin is conservatively assumed to coincide with fault
    # inception. A static point cannot detect how long this condition lasts.
    if admissible and point["zone"] == "island" and pcs_u1 is not None and pcs_u1 < .30 and nominal_clear_s is not None:
        conditional = round(PCS_S - nominal_clear_s, 6)
    keys = {k: v for k, v in point.items() if k != "phase_diff"}
    return dict(
        **keys, protection_module=module, settings_zone=ZONES[point["zone"]]["name"],
        time_grading_s=ZONES[point["zone"]]["grading_s"], scenario=case, trip_device=device,
        initiating_trip_s=operation_s, bf_wait_s=fail_wait, substitute_command_s=substitute_command_s,
        breaker_open_s=breaker_s, nominal_isolation_s=nominal_clear_s,
        margin_2s_budget_s=None if nominal_clear_s is None else round(PCS_S - nominal_clear_s, 6),
        margin_2s_conditional_s=conditional, pcs_timing_condition=pcs_state(point),
        breakers=breakers, residual_path=local_sources, physical_path_status=path_status,
        relay_status=pickup_status, setting_basis=pickup.get("setting_basis", ""),
        relay_threshold_a=pickup.get("threshold_a"), relay_sensitivity=pickup.get("current_sensitivity"),
        upstream_ct_at_far_end_fault_a=upstream_a, pairwise_coordination=coordination,
        nominal_path_statically_supported=int(admissible),
    )


def no_trip(point, module, case, text, result):
    return budget(point, module, case, "无自动出口", None, "", text, result, "无自动切除时间")


def feeder_cases(point, settings):
    delta = ZONES[point["zone"]]["grading_s"]
    tag = point["location"]
    if point["fault"] == "LG":
        result = {"status": "10 kV 不接地，先选线或告警"}
        return [no_trip(point, FEEDER, case, "单相接地不预设过流跳闸，逐馈零序与实物选线待证", result)
                for case in ("normal", "primary_refusal", "breaker_failure")]
    pickup = test_feeder(point, settings[tag])
    backup, near, current, pairing = feeder_outlet(point)
    near_s = 2 * delta if backup == "10 kV 母联" else 3 * delta
    normal_exits = "CB_" + tag
    upstream = near
    possible_sources = "10 kV Ⅰ段本地电机或临时接入电源可能仍向故障馈入。联跳后再核清除"
    if backup == "10 kV 母联":
        upstream += "，按供电通路核Ⅱ号主变低压侧"
    return [
        budget(point, FEEDER, "normal", tag + " 过流", delta, normal_exits,
               "馈线末端为研究静态负荷。现场下游电源及支线须复查", pickup,
               "相应馈线首端分闸后切断建模来电", source_cut=True,
               upstream_a=current, coordination=pairing),
        budget(point, FEEDER, "primary_refusal", backup, near_s, near, possible_sources,
               {"status": "上级门槛和临界配合尚待验证"},
               "隔离外来电源的研究出口", upstream_a=current, coordination=pairing),
        budget(point, FEEDER, "breaker_failure", "馈线断路器失灵联跳", delta, upstream + "，核本段电机和全部就地馈入出口",
               possible_sources, pickup, "替代开关及失灵逻辑待验证", bf=True, upstream_a=current, coordination=pairing),
    ]


def station_inside_cases(point, settings, phase_study_ok):
    delta = ZONES[point["zone"]]["grading_s"]
    pickup = test_station(point, settings, phase_study_ok)
    direction = test_directional(point, settings)
    outputs = "CB_ST35_NEW、CB_ST35_LOAD"
    cases = [
        budget(point, STATION, "normal", "站间Ⅰ回 87L", LINE_DIFF_S, outputs,
               "有效双端差动及通信通道，双端均成功开断", pickup,
               "双端开断切断本站间Ⅰ回的全部来电", source_cut=True),
        budget(point, STATION, "primary_refusal", "两端 67 或独立远跳", 3 * delta, outputs,
               "一端弱馈时仅强侧开断无法隔离经Ⅱ回和两站 35 kV 母联的反送",
               {"status": direction}, "独立双端跳闸通道待验证", coordination="方向、电流灵敏度及远跳成功须同时成立"),
    ]
    for failed, side in (("新能源站端","NEW"), ("负荷站端","LOAD")):
        path = f"{failed}所在 35 kV Ⅰ段母联、全部本段进线与母线分区出口，联跳对侧线路端"
        cases.append(budget(point, STATION, "breaker_failure_" + side.lower(), failed + "线路开关失灵联跳", LINE_DIFF_S,
                            path, "故障端继续经本端母线和Ⅱ回来电，直至所有相邻电源隔离",
                            pickup, "替代出口、失灵启动和联跳路径待验证", bf=True))
    return cases


def station_outside_cases(point, settings):
    pickup = test_station(point, settings)
    direction = test_directional(point, settings)
    delta = ZONES[point["zone"]]["grading_s"]
    fault = point["location"]
    is_35 = fault in ("NEW35", "LOAD35")
    side_name = "新能源站" if fault == "NEW35" else "负荷站"
    if is_35:
        bus_device = side_name + " 35 kV Ⅰ段母线保护"
        zone_outputs = side_name + " 35 kV Ⅰ段母联、同段站间线端、全部本段馈入与出线"
        backup = "对端线路 67 延时后备"
        back_time = 3 * delta
        back_outputs = "站间Ⅰ回对端开关，另核Ⅱ回和故障段就地进线"
        local_sources = "开Ⅰ回对端只切本支路，可能继续经Ⅱ回及故障站当地馈入"
        back_pickup = {"status": direction}
        fail_basis = "故障母线相邻区段与两站线路端的实际联跳出口待证"
    else:
        if point["fault"] == "LG":
            return [no_trip(point, STATION, case, "10 kV 单相接地选线或告警，35 kV 87L 保持制动", pickup)
                    for case in ("normal", "primary_refusal", "breaker_failure")]
        fault_section = fault.removeprefix("LOAD10_")
        bus_device = f"负荷站 10 kV {fault_section} 段母线保护"
        zone_outputs = f"故障段进线、可能在运的母联及该段馈出"
        backup = "供电主变低压侧后备"
        back_time = 3 * delta
        back_outputs = "当班实际供电主变低压断路器，转供时同时核母联"
        local_sources = "仅切主变进线时，故障段本地电机或临时电源仍可能馈入"
        back_pickup = {"status": "上级实际电流与临界配合未证"}
        fail_basis = "需核主变高侧、母联和实际馈入的替代跳闸，不延伸整定"
    return [
        budget(point, STATION, "normal", bus_device + "，87L 区外制动", BUS_DIFF_S, zone_outputs,
               "母线保护及全边界出口仅作研究时限参照", pickup, "需核完整母线保护出口"),
        budget(point, STATION, "primary_refusal", backup, back_time, back_outputs, local_sources,
               back_pickup, "只能列后备名义时限，未证完整隔离",
               coordination=(pickup["status"] + ("。67 与低压主变后备若同启，时限差为 0" if not is_35 else "。候选 67 与本侧母差的名义级差为 " + f"{back_time - BUS_DIFF_S:.2f} s"))),
        budget(point, STATION, "breaker_failure", "故障母线开关失灵联跳", BUS_DIFF_S,
               zone_outputs + "，核相邻开关、远跳与其他电源",
               fail_basis, pickup, "替代出口待验证", bf=True),
    ]


def calculate(points, settings):
    """Read normalized point dictionaries and T2 settings. Return one row per scenario."""
    rows = []
    for point in points:
        if point["location"] in FEEDERS:
            subset = feeder_cases(point, settings["feeders"])
        elif point["fault_zone"] == "internal":
            domain = "base_plus_1p1" if point["pcs_limit_pu"] == 1.1 else "base"
            if point["bess_count"] == 1:
                domain = "base_plus_single"
            qualified = any(w["domain"] == domain and w["fault_group"] == "phase" and w["biased_pass"] for w in settings.get("diff_windows", []))
            subset = station_inside_cases(point, settings["station"], qualified)
        elif point["fault_zone"] == "external":
            subset = station_outside_cases(point, settings["station"])
        else:
            raise ValueError(f"No protection route for {point['point_id']}")
        rows.extend(subset)
    return rows


def load_points(directory):
    points = []
    files = (PF_INPUT,) + OFFLINE
    log = json.loads((directory / "t1_pf_log.json").read_text(encoding="utf-8"))
    bad = {}
    for index, record in enumerate(log):
        messages = record.get("lf", {}).get("messages", [])
        for line in messages:
            if "不能将电压保持在设定值" not in line and "cannot maintain" not in line.lower():
                continue
            obtained = re.search(r"\bv\s*=\s*([0-9.]+)\s*p\.u\.", line, flags=re.I)
            if obtained and not .9 <= float(obtained.group(1)) <= 1.1:
                key = (record["mode"], record["section"], record["event"], record["method"],
                       finite(record, "pcs_limit"), int(record["bess_count"]))
                bad.setdefault(key, (float(obtained.group(1)), index))
    for file in files:
        with (directory / file).open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                if file == PF_INPUT:
                    key = (row["mode"], row["section"], row["event"], row["method"],
                           finite(row, "pcs_limit"), int(row["bess_count"]))
                    if key in bad:
                        val, index = bad[key]
                        row["_prefault_control_problem"] = f"t1_pf_log.json[{index}] 控制器报告 {val:.4f} p.u."
                points.append(normalize(row, file, reader.line_num))
    assert points
    assert len({(point["source_file"], point["source_line"]) for point in points}) == len(points)
    return points


def check_relays(rows):
    """Prevent unsupported features from being counted as an accepted time budget."""
    for row in rows:
        margin = row["margin_2s_conditional_s"]
        time = row["nominal_isolation_s"]
        source_quality = row["source_quality"]
        if margin is not None:
            assert row["nominal_path_statically_supported"] == 1
            assert row["scenario"] == "normal" and row["zone"] == "island"
            assert source_quality in ("有效", "单机仅在 S 圆无功能力下静态成立")
            assert row["pcs_u1_min_pu"] < .30
        if time is None:
            assert row["margin_2s_budget_s"] is None and margin is None
        elif row["scenario"].startswith("breaker_failure"):
            assert abs(time - (row["initiating_trip_s"] + .25 + .06)) < 1e-10
        else:
            assert abs(time - (row["initiating_trip_s"] + .06)) < 1e-10
        if row["protection_module"] == FEEDER and row["fault"] == "LG":
            assert time is None


def summary(rows, points):
    grouped = {}
    for mod in (FEEDER, STATION):
        for group in ZONES:
            for scenario in ("normal", "primary_refusal", "breaker_failure"):
                members = [r for r in rows if r["protection_module"] == mod and r["zone"] == group
                           and r["scenario"].startswith(scenario)]
                values = [r for r in members if r["margin_2s_budget_s"] is not None]
                accepted = [r for r in members if r["margin_2s_conditional_s"] is not None]
                smallest = min(values, key=lambda r: r["margin_2s_budget_s"], default=None)
                actual = min(accepted, key=lambda r: r["margin_2s_conditional_s"], default=None)
                key = f"{mod}/{ZONES[group]['name']}/{scenario}"
                grouped[key] = dict(
                    rows=len(members), time_budget_rows=len(values), static_full_isolation_rows=sum(
                        r["nominal_path_statically_supported"] for r in members),
                    min_nominal_margin_2s_s=smallest["margin_2s_budget_s"] if smallest else None,
                    min_nominal_margin_point=smallest["point_id"] if smallest else None,
                    min_nominal_margin_scenario=smallest["scenario"] if smallest else None,
                    min_nominal_margin_outlet=smallest["trip_device"] if smallest else None,
                    min_nominal_margin_source=(f'{smallest["source_file"]}:{smallest["source_line"]}' if smallest else None),
                    min_conditional_margin_2s_s=actual["margin_2s_conditional_s"] if actual else None,
                    min_conditional_margin_point=actual["point_id"] if actual else None,
                    min_conditional_margin_source=(f'{actual["source_file"]}:{actual["source_line"]}' if actual else None),
                )
    return dict(
        points=len(points), scenario_rows=len(rows), contacts_s=OPEN_S, bf_extra_s=FAILURE_S, raw_pcs_timer_s=PCS_S,
        quality_counts={q: sum(p["source_quality"] == q for p in points) for q in sorted({r["source_quality"] for r in points})},
        zone_minima=grouped,
    )


def attach_coordination(cases, path):
    """Join resistance-sweep results at the lower feeder's own pickup."""
    indexed = {}
    if path.is_file():
        with path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            for r in reader:
                key = (r["mode"], r["section"], r["event"], finite(r, "pcs_limit"), r["feeder"], r["fault"], r.get("upper_ct"))
                indexed[key] = (reader.line_num, r)
    k4_path = path.with_name("k4_coordination_boundary.csv")
    k4_by_source = {}
    if k4_path.is_file():
        with k4_path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            for r in reader:
                if r["valid"] != "1" or r["status"] != "converged":
                    continue
                key = (r["source"], int(r["source_line"]))
                assert key not in k4_by_source
                k4_by_source[key] = (reader.line_num, r)
    for r in cases:
        r.update(coord_boundary_source="", coord_boundary_scope="", coord_boundary_status="", coord_boundary_r_ohm=None,
                 coord_boundary_downstream_a=None, coord_boundary_upstream_a=None,
                 coord_upstream_candidate_lower_a=None, coord_near_candidate_upper_a=None,
                 coord_far_candidate_upper_a=None, coord_near_candidate_window_a=None,
                 coord_transfer_transformer_source="", coord_transfer_transformer_actual_a=None,
                 coord_transfer_transformer_min_for_coord_a=None, coord_transfer_transformer_max_far_a=None)
        if r["protection_module"] != FEEDER or r["fault"] == "LG":
            continue
        if r["method"] == "K4":
            pair = k4_by_source.get((r["source_file"], r["source_line"]))
            if pair is None:
                r["coord_boundary_status"] = "无同模型同故障型下级临界动作量测"
                continue
            lineno, sample = pair
            assert (sample["section"], int(sample["bess_count"]), finite(sample,"pcs_limit"),
                    sample["feeder"], sample["fault"], sample["neg"]) == (
                    r["section"], r["bess_count"], r["pcs_limit_pu"], r["location"], r["fault"], r["neg_strategy"])
            lower = finite(sample, "coordination_lower_1p1_a")
            near = finite(sample, "near_backup_upper_1p3_a")
            result = "单点有候选窗口" if lower <= near else "单点无窗"
            r.update(coord_boundary_source=f"{k4_path.name}:{lineno}", coord_boundary_scope=sample["scope"],
                     coord_boundary_status="K4 同方式相量和下级临界计算，" + result,
                     coord_boundary_r_ohm=finite(sample,"boundary_rf_ohm"),
                     coord_boundary_downstream_a=finite(sample,"downstream_boundary_a"),
                     coord_boundary_upstream_a=finite(sample,"upstream_boundary_max_a"),
                     coord_upstream_candidate_lower_a=lower, coord_near_candidate_upper_a=near,
                     coord_far_candidate_upper_a=finite(sample,"remote_backup_upper_1p2_a"),
                     coord_near_candidate_window_a=near - lower)
            if r["scenario"] == "primary_refusal":
                r["relay_status"] = "K4 " + result + "，实际装置门槛及隔离出口待证"
            continue
        if r["bess_count"] == 1:
            r["coord_boundary_status"] = "仅一台储能的临界点未扫描"
            continue
        upper_ct = "tie10" if r["mode"] in ("M22","M23") else "tr_I_lv"
        key = (r["mode"], r["section"], r["event"], r["pcs_limit_pu"], r["location"], r["fault"], upper_ct)
        if key not in indexed:
            fallback = (*key[:-1], "")
            if fallback in indexed:
                lineno, error_row = indexed[fallback]
                r["coord_boundary_source"] = f"{path.name}:{lineno}"
                r["coord_boundary_status"] = "原生临界扫描未取得有效点"
            else:
                r["coord_boundary_status"] = "本点无同条件下级临界动作量测"
            continue
        lineno, s = indexed[key]
        lower = finite(s, "upper_min_for_coord_a")
        near = finite(s, "upper_max_near_a")
        r.update(coord_boundary_source=f"{path.name}:{lineno}",
                 coord_boundary_status="同方式与故障续算。PF 完全法临界点",
                 coord_boundary_r_ohm=finite(s,"rf_ohm"),
                 coord_boundary_downstream_a=finite(s,"downstream_actual_a"), coord_boundary_upstream_a=finite(s,"upper_actual_a"),
                 coord_upstream_candidate_lower_a=lower, coord_near_candidate_upper_a=near,
                 coord_far_candidate_upper_a=finite(s,"upper_max_far_a"),
                 coord_near_candidate_window_a=None if lower is None or near is None else near - lower)
        if upper_ct == "tie10":
            distant = indexed.get((*key[:-1], "tr_II_lv"))
            if distant is not None:
                second_line, far = distant
                r.update(coord_transfer_transformer_source=f"{path.name}:{second_line}",
                         coord_transfer_transformer_actual_a=finite(far,"upper_actual_a"),
                         coord_transfer_transformer_min_for_coord_a=finite(far,"upper_min_for_coord_a"),
                         coord_transfer_transformer_max_far_a=finite(far,"upper_max_far_a"))
        if r["method"] != "complete" or (r["zone"] == "island" and r["fault"] != "3PH"):
            r["coord_boundary_status"] += "，作为异方法对照"
        if r["zone"] == "island" and r["source_quality"] != "有效":
            r["coord_boundary_status"] += "，该源故障点不计通过"


    scopes = {}
    for number, item in k4_by_source.values():
        scopes.setdefault(item["scope"], []).append((number, item))
    output = {}
    for scope, group in scopes.items():
        line_lo, item_lo = max(group, key=lambda pair: finite(pair[1], "coordination_lower_1p1_a"))
        line_hi, item_hi = min(group, key=lambda pair: finite(pair[1], "near_backup_upper_1p3_a"))
        lo, hi = finite(item_lo, "coordination_lower_1p1_a"), finite(item_hi, "near_backup_upper_1p3_a")
        output[scope] = dict(points=len(group), lower_a=lo, upper_a=hi, window_exists=lo <= hi,
                             n_point_no_window=sum(item["point_window"] == "0" for _, item in group),
                             lower_source=f"{k4_path.name}:{line_lo}", upper_source=f"{k4_path.name}:{line_hi}")
    return output


def report(result):
    labels = {"normal":"正常动作", "primary_refusal":"主保护拒动", "breaker_failure":"断路器失灵"}
    window_names = {"primary_4pcs_1p5":"四台，1.5 In", "conservative_4pcs_1p1":"四台，1.1 In",
                    "conditional_single_s_circle":"单台 S 圆，1.5 / 1.1 In"}
    windows = "\n".join(
        f"| {window_names[key]} | {g['points']} | {g['lower_a']:.2f} | {g['upper_a']:.2f} | "
        f"{'有窗' if g['window_exists'] else '无窗'} | {g['n_point_no_window']} |"
        for key, g in result["k4_coordination"].items()
    )
    def show(val):
        return "未取证" if val is None else f"{val:.2f}"
    return """# T4 两张间隔卡｜第 7 步保护时序与 PCS 裕度

相间短路的馈线出口延时按并网 0.30 s、孤岛 0.20 s。10 kV 母联和主变低压后备以两级、三级级差核对，研究时限分别为并网 0.60 s 和 0.90 s、孤岛 0.40 s 和 0.60 s。协调站间线路两端母差和上游电源时，87L 和母线保护采用 0.03 s 研究预算，67 采用并网 0.90 s、孤岛 0.60 s。支路分闸采用 0.06 s，失灵联跳在原跳令后加 0.25 s，再计健康替代开关的 0.06 s。时限由故障发生时分别起算。

每条预算对应到 [T1 原生点](t1_pf_faults.csv)、[岛内馈线 K4](k4_island_feeders.csv) 或 [岛内站间线 K4](k4_island_station_line.csv) 的 CSV 行号。T3 逐点保留主保护正常、一级拒动及开关失灵。对站间Ⅰ回的区内故障，新能源站端与负荷站端失灵分别列行。对区外故障先核故障母线保护及 87L 制动，主保护拒动后按实际 35 kV/10 kV 供电拓扑列开断点。10 kV 单相接地按选线或告警，无自动跳闸预算。

| 间隔 / 定值区 / 情景 | 记录数 | 最小名义裕度 s | 控制点 | 有条件静态裕度 s |
| --- | ---: | ---: | --- | ---: |
""" + "\n".join(
        f"| {key.rsplit('/',1)[0]} / {labels[key.rsplit('/',1)[1]]} | {m['rows']} | {show(m['min_nominal_margin_2s_s'])} | "
        f"{m['min_nominal_margin_source'] or '—'} | {show(m['min_conditional_margin_2s_s'])} |"
        for key,m in result["zone_minima"].items()
    ) + """

**名义裕度**用 2 s 减预算开断时间，保留所有电流范围、启动、拒动或失灵的限制。只有启动灵敏度和模拟出口下的来源隔离均成立、同时静态 PCS 端正序残压低于 0.3 p.u. 时，才给出**有条件静态裕度**。它仍需同一工况低压持续时间的动态证据。原 ⑧/⑩ 的适用条件见[探查](probe_report.md)。并网只列 2 s 的算术对照。拒动与失灵中的断路器只有在联跳和当地电源状态均核实时可计全清时间。

**初态检查。** M21/S006 单台储能的原生潮流虽然收敛，站级控制器仍报告电压 2.1036 p.u. 且无功触限。同断面 K4 单机要求 17.653 MW、10.589 Mvar，有功下的 S 圆上限约 17.984 Mvar。静态时序及裕度仅在 PCS 能提供这项无功、投运接线和运行点相同的条件下适用。旧固定 5.04 Mvar 的 PF 原生单机仅作敏感性，排除在静态通过和有条件裕度统计之外。

**物理通路。** 10 kV 母联退出时，主变低压侧开断只切外来电源，本地电机仍可能馈入。M22/M23 的Ⅰ段转供先核母联临界流，并核Ⅱ号主变低压侧，按实际开关位和就地电源判断。35 kV 两回线路和两站母联可能形成旁路。联跳仅开一端或仅开Ⅰ回，仍需核对故障站相邻线路及本地电源是否在运。67 候选时限与主变低压后备同挡。如对应 10 kV 区外故障两者方向开放且同时启动，级差为 0。两端方向保护的开启、弱馈远跳、母差出口、机械失灵出口均在逐行表中单列。

## M21 主变低压侧与馈线临界配合

[PF 原生临界扫描](coordination_boundary.csv)与[同模型 K4 临界扫描](k4_coordination_boundary.csv)均取馈线实际电流刚达到本组拾取值的故障。这一时刻上级实流乘 1.1 给出配合下限。同一设备保护范围内的近后备电流除以 1.3 给出灵敏度上限。K4 按固定负序导纳分别取得三相和两相临界点，统计限于所扫断面和故障水平。

| 运行条件 | 有效临界点 | 共同下限 A | 共同上限 A | 共同窗口 | 单点无窗数 |
| --- | ---: | ---: | ---: | --- | ---: |
""" + windows + """

四台在 1.5 In 与 1.1 In 均有研究窗口。单台 S 圆的联合范围无解，因此即使单机满足静态无功能力，也只能逐工况检查门槛及线端隔离。时序表继续保留一级拒动的名义时间。现场继电器设置、主变低压侧开断后本地电机短时反送及替代跳闸须另取证。其他未取得同模型同类型的临界点保留待证。不同故障或计算方法的同名测点仅作对照。

[逐故障时间链](time_chain.csv) · [统计、控制点和输入哈希](time_chain_summary.json)
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=HERE)
    parser.add_argument("--settings", type=Path, default=None)
    args = parser.parse_args()
    directory = args.directory
    setting_file = args.settings or directory / "t2_settings.json"
    settings = json.loads(setting_file.read_text(encoding="utf-8-sig"))
    points = load_points(directory)
    cases = calculate(points, settings)
    check_relays(cases)
    k4_coordination = attach_coordination(cases, directory / "coordination_boundary.csv")
    with (directory / "time_chain.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(cases[0]))
        writer.writeheader()
        writer.writerows(cases)
    result = summary(cases, points)
    files = [setting_file, *(directory / name for name in (PF_INPUT,) + OFFLINE), directory / "t1_pf_log.json"]
    result["k4_coordination"] = k4_coordination
    coordination_file = directory / "coordination_boundary.csv"
    if coordination_file.is_file():
        files.append(coordination_file)
    k4_coordination_file = directory / "k4_coordination_boundary.csv"
    if k4_coordination_file.is_file():
        files.append(k4_coordination_file)
    result["sha256"] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    (directory / "time_chain.md").write_text(report(result), encoding="utf-8")
    (directory / "time_chain_summary.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    print(f"T3 time and isolation budgets for {len(points)} fault rows, {len(cases)} scenarios")


if __name__ == "__main__":
    main()
