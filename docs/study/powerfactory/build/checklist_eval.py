"""Evaluate every T4 checklist row using a fresh native object inventory and field readback."""
import math
import struct
from collections import Counter
from decimal import Decimal


def _single(value):
    return struct.unpack("f", struct.pack("f", value))[0]


def _native_equal(actual, source):
    if isinstance(source, (int, float)):
        return isinstance(actual, (int, float)) and (actual == source or actual == _single(source))
    return actual == source


def _rounding(value):
    """Half a unit in the last place of the handover's nine significant digits."""
    return Decimal(0) if value == 0 else Decimal(5).scaleb(value.adjusted() - 9)


def _name(path):
    return path.rsplit("\\", 1)[-1].rsplit(".", 1)[0]


def evaluate(tables, checklist, raw):
    values = {}
    for rec in raw["values"]:
        key = (rec["kind"], rec["id"], rec["semantic"])
        values.setdefault(key, []).append(rec)
    for obs in raw.get("observations", []):
        key = (obs["kind"], obs["id"], obs["semantic"])
        result = "通过" if "actual" in obs and not obs.get("error") else "未通过"
        values.setdefault(key, []).append({**obs, "result": result})
    inventory = raw["inventory"]
    names = {kind: [r[next(iter(r))] for r in rows] for kind, rows in tables.items()}
    rows_by_id = {r[next(iter(r))]: r for rows in tables.values() for r in rows}
    result = []

    for check in checklist:
        group, item, expected = (check[k] for k in ("group", "item", "expected"))
        out = {**check, "actual": "", "delta": "", "status": "未通过", "note": ""}
        problems, notes = [], []
        rounded = False

        def field(kind, object_id, semantic, source=None, unit=None):
            nonlocal rounded
            records = values.get((kind, object_id, semantic), [])
            if len(records) != 1:
                raise ValueError(f"{object_id}.{semantic} 的独立回读为 {len(records)} 条")
            rec = records[0]
            value = rec["actual"]
            if rec["result"] != "通过":
                problems.append(f"{object_id}.{semantic} 回读校验未通过")
            if unit and rec["unit"].strip() != unit:
                problems.append(f"{object_id}.{semantic} 单位 {rec['unit']}，预期 {unit}")
            if source is not None:
                if not _native_equal(value, source):
                    problems.append(f"{object_id}.{semantic}={value!r}，预期 {source!r}")
                elif value != source:
                    rounded = True
            return value

        def validate_members(kind):
            actual_ids = [_name(path) for path in inventory[kind]]
            if Counter(actual_ids) != Counter(names[kind]):
                problems.append(f"{kind} 对象清单的身份或唯一性与交接表不符")
            return actual_ids

        def sum_inputs(kind, semantic, column, unit, selected=None):
            nonlocal rounded
            validate_members(kind)
            sources, samples = [], []
            for object_id in names[kind]:
                r = rows_by_id[object_id]
                if selected and not selected(r):
                    continue
                source = Decimal(r[column])
                samples.append(field(kind, object_id, semantic, float(source), unit))
                sources.append(source)
            if not sources:
                raise ValueError("无可计入的源对象")
            actual = math.fsum(samples)
            check_sum(sources, actual)

        def check_sum(sources, actual):
            nonlocal rounded
            expected_decimal = Decimal(expected)
            source_total = sum(sources, Decimal(0))
            budget = sum((_rounding(q) for q in sources), _rounding(expected_decimal))
            if abs(source_total - expected_decimal) > budget:
                problems.append(f"交接分项合计 {source_total} 与清单 {expected_decimal} 不符")
            if source_total != expected_decimal:
                rounded = True
            out["actual"] = actual
            out["delta"] = actual - float(expected)
            if out["delta"] != 0:
                notes.append("保留 PF 回读合计减清单的原始差值。")

        try:
            if group == "元件数量":
                actual = len(validate_members(item))
                out["actual"] = actual
                out["delta"] = actual - int(expected)
                if out["delta"]:
                    problems.append("对象数量不一致")
            elif group == "各电压等级母线数":
                validate_members("bus")
                level = float(item.split()[0])
                count = 0
                for bus in names["bus"]:
                    actual = field("bus", bus, "voltage", float(rows_by_id[bus]["vn_kv"]), "kV")
                    count += _native_equal(actual, level)
                out.update(actual=count, delta=count - int(expected))
                if out["delta"]:
                    problems.append("电压等级母线数量不符")
            elif group == "变压器变比与接线组别":
                kind = "transformer"
                validate_members(kind)
                r = rows_by_id[item]
                hv = field(kind,item,"hv_voltage",float(r["vn_hv_kv"]),"kV")
                lv = field(kind,item,"lv_voltage",float(r["vn_lv_kv"]),"kV")
                kva = field(kind,item,"rating",float(r["sn_mva"]),"MVA")
                wh = field(kind,item,"hv_winding",r["hv_connection"])
                wl = field(kind,item,"lv_winding",r["lv_connection"])
                clock = field(kind,item,"clock",float(r["phase_shift_degree"])/30)
                group_read = f"{wh}{str(wl).lower()}{int(clock)}"
                # Keep the unrounded binary readback in the note; concise text uses 7 significant digits.
                actual = f"{hv:.7g}/{lv:.7g} kV {group_read} {kva:.7g} MVA"
                source = f"{r['vn_hv_kv']}/{r['vn_lv_kv']} kV {r['vector_group']} {r['sn_mva']} MVA"
                tap = int(r["oltc"])
                field(kind,item,"tap_installed",tap)
                active = field(kind,item,"on_load_tap",tap)
                if tap or active:
                    lo = field(kind,item,"tap_min",int(r["tap_min"]))
                    hi = field(kind,item,"tap_max",int(r["tap_max"]))
                    step = field(kind,item,"tap_step",float(r["tap_step_percent"]),"%")
                    side = field(kind,item,"tap_side",0 if r["tap_side"]=="hv" else 1)
                    side_label = {0:"hv",1:"lv"}.get(side,str(side))
                    actual += f" OLTC {lo}..{hi}×{step:.7g}% {side_label}"
                    source += f" OLTC {r['tap_min']}..{r['tap_max']}×{r['tap_step_percent']}% {r['tap_side']}"
                out["actual"] = actual
                notes.append(f"原始高/低压 {hv!r}/{lv!r} kV，容量 {kva!r} MVA。")
                if source != expected or group_read != r["vector_group"]:
                    problems.append("组别或源数据描述不符")
            elif group == "负荷与电源总量":
                if item.startswith("负荷额定"):
                    is_p = "有功" in item
                    sum_inputs("load","rated_p" if is_p else "rated_q","p_rated_mw" if is_p else "q_rated_mvar",check["unit"])
                elif item.startswith("电动机"):
                    kind = "motor"
                    validate_members(kind)
                    samples, sources = [], []
                    for obj in names[kind]:
                        r = rows_by_id[obj]
                        p_kw = field(kind,obj,"mechanical_power_kw",float(r["pn_mech_mw"])*1000,"kW")
                        pf = field(kind,obj,"rated_pf",float(r["cos_phi"]))
                        efficiency = field(kind,obj,"efficiency_pct",float(r["efficiency_percent"]),"%")
                        source = Decimal(r["p_el_rated_mw"])
                        field(kind,obj,"electric_p",float(source),"MW")
                        actual = p_kw / (efficiency / 100) / 1000
                        apparent = field(kind,obj,"apparent_power_kva",unit="kVA")
                        expected_s = float(r["s_rated_mva"]) * 1000
                        reconstructed = _single(_single(100 * p_kw / efficiency) / pf)
                        if apparent not in (100 * p_kw / efficiency / pf, reconstructed,
                                            _single(100 * p_kw / efficiency / pf)):
                            problems.append(f"{obj} 原生派生容量与铭牌回算不一致")
                        notes.append(f"{obj} 机械 {p_kw:.10g} kW，电功率 {actual:.10g} MW，"
                                     f"派生容量 {apparent:.12g} kVA，与交接差 {apparent - expected_s:+.9g} kVA。")
                        dc = Decimal
                        source_p = dc(r["pn_mech_mw"]) * 100 / dc(r["efficiency_percent"])
                        if abs(source_p - source) > _rounding(source):
                            problems.append(f"{obj} 交接 Pn/效率与交接电功率不一致")
                        source_s = source_p / dc(r["cos_phi"])
                        rated_s = dc(r["s_rated_mva"])
                        if abs(source_s - rated_s) > _rounding(rated_s):
                            problems.append(f"{obj} 交接 Pn/效率/cosφ 与交接额定容量不一致")
                        samples.append(actual)
                        sources.append(source)
                    check_sum(sources, math.fsum(samples))
                elif item.startswith("变流器"):
                    technology = item.split("（")[1].split("）")[0]
                    sum_inputs("static_generator","rated_mva","sn_mva","MVA",lambda r:r["kind"]==technology)
                elif item.startswith("柴发"):
                    sum_inputs("synchronous_machine","rated_mva","sn_mva","MVA")
                elif item.startswith("电容器"):
                    validate_members("shunt")
                    sources, samples = [], []
                    for obj in names["shunt"]:
                        r=rows_by_id[obj]
                        count=field("shunt",obj,"maximum_steps",int(r["steps"]))
                        source=Decimal(r["q_rated_mvar"])
                        power=field("shunt",obj,"rated_q_per_step",float(source)/int(r["steps"]),"Mvar")
                        sources.append(source)
                        samples.append(power*count)
                    check_sum(sources,math.fsum(samples))
                elif item.startswith("光伏阵列"):
                    pv = [r for r in tables["static_generator"] if r["kind"]=="pv"]
                    if not pv or any(r["dc_side"]!="not_modelled" for r in pv):
                        problems.append("直流侧范围与清单不一致")
                    else:
                        out["status"] = "仅资料核对"
                        notes.append("交接清单给出直流侧 MWp。建设范围只含交流侧，PF 回读和差值留空。")
                else:
                    raise ValueError("未知合计项目")
            else:
                raise ValueError("未知清单分组")
        except (KeyError,ValueError,TypeError,IndexError,ArithmeticError) as exc:
            problems.append(str(exc))
        if problems:
            out["status"] = "未通过"
        elif out["status"] != "仅资料核对":
            out["status"] = "通过"
            if rounded:
                notes.append("核对含交接表九位有效数字或 PF 单精度表示。")
        out["note"] = " ".join(problems + notes)
        result.append(out)
    return result

