"""Flatten independent PowerFactory readbacks into field, parameter and discrepancy tables."""
from collections import Counter, defaultdict
from decimal import Decimal
from itertools import product
import json
import math
import operator
import struct


PARAMETER_KEYS = ("kind", "id", "record_type", "columns", "source_values", "object",
                  "cls", "attribute", "semantic", "unit", "requested", "actual", "delta",
                  "status", "conversion", "error", "source_arithmetic_delta")
MAPPING_KEYS = ("kind", "columns", "equipment_count", "covered_count", "native_fields",
                "units", "status", "status_counts", "conversion", "source_values", "actual")
FAILURES = {"未通过", "待工程输入", "缺少回读", "未映射", "交接算术差异"}
SCENARIO = {"interlock_grid", "interlock_island", "oltc_blocked_when", "control_grid",
            "control_island", "island_role", "island_q_sharing", "grid_q_control",
            "island_voltage_target_pu", "parallel_operation"}


def csv_value(value):
    if value is None:
        return ""
    if isinstance(value, (list, dict, tuple)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return value


def columns_of(text):
    return [x.strip() for x in text.split(",") if x.strip()]


def packed(keys, values):
    return {key: csv_value(values.get(key, "")) for key in keys}


def rounding_radius(value):
    """The handover writer uses .9g and suppresses trailing zeros."""
    d = Decimal(str(value)).copy_abs()
    if not d:
        return 0.0
    return float(Decimal("0.5").scaleb(d.adjusted() - 8))


def f32(value):
    return struct.unpack("f", struct.pack("f", value))[0]


def variants(value):
    return {value, f32(value)}


def op(left, right, func):
    return {v for a in left for b in right for v in variants(func(a,b))}


def source_interval(function, values, reference):
    limits = [(v - rounding_radius(v), v + rounding_radius(v)) for v in values]
    outputs = [function(*sample) for sample in product(*limits)]
    radius = rounding_radius(reference)
    return min(outputs) <= reference + radius and max(outputs) >= reference - radius


def evaluate(tables, raw):
    """Return one row per CSV field, every measured input, and unresolved differences."""
    by_id = {(kind, next(iter(row.values()))): row for kind, entries in tables.items() for row in entries}
    owners = defaultdict(list)
    lookup = {}
    details = []
    inventory = {kind: {str(path).split("\\")[-1].rsplit(".", 1)[0]: path for path in paths}
                 for kind, paths in raw.get("inventory", {}).items()}

    def owner_rows(kind, key):
        if (kind, key) in by_id:
            return [(kind, key)]
        if kind == "controller":
            return [(k, obj) for (k, obj), row in by_id.items() if k == "transformer" and row["oltc"] == "1"]
        return []

    def add(kind, key, cols, **kw):
        codes = columns_of(cols)
        scope = owner_rows(kind, key)
        originals = {f"{k}/{obj}": {col: by_id[k,obj][col] for col in codes if col in by_id[k,obj]}
                     for k, obj in scope}
        source_values = next(iter(originals.values())) if len(originals) == 1 else originals
        detail = packed(PARAMETER_KEYS, dict(kind=kind, id=key, columns=cols, source_values=source_values, **kw))
        details.append(detail)
        for k, obj in scope:
            for col in codes:
                if col in by_id[k,obj]:
                    owners[k,obj,col].append(detail)
        return detail

    for v in raw.get("values", []):
        kind, key = v["kind"], v["id"]
        kw = {k: v[k] for k in ("object","cls","attribute","semantic","unit","requested","actual","delta","conversion","error") if k in v}
        kw["status"] = "通过" if v.get("result") == "通过" else "未通过"
        kw["record_type"] = v.get("role", "element")
        detail = add(kind, key, v.get("columns", ""), **kw)
        lookup[kind,key,v["semantic"]] = (detail, v)
    for link in raw.get("topology", []):
        tag = link["connection"]
        if tag in {"associated_switch.element", "associated_switch.bus"}:
            col = "switch"
        elif tag.startswith("pcc_switch."):
            col = "pcc_switch," + tag.split(".", 1)[1]
        else:
            col = tag.split(".", 1)[0]
        add(link["kind"], link["id"], col, record_type="topology", object=link.get("path",""),
            semantic=tag, attribute="连接回读", requested=link["expected"], actual=link.get("actual",""),
            status="通过" if link.get("result")=="通过" else "未通过",
            error="" if link.get("result")=="通过" else "连接对象与交接表不一致")
    for (kind,key), row in by_id.items():
        if kind != "switch":
            continue
        path = inventory.get(kind, {}).get(key, "")
        observed = str(path).rsplit(".", 1)[-1] if path else ""
        expected = {"bus_bus":"ElmCoup","element":"StaSwitch"}[row["kind"]]
        add(kind, key, "kind", record_type="class", object=path, cls=observed, attribute="GetClassName",
            requested=expected, actual=observed, status="通过" if observed==expected else "未通过",
            error="" if observed==expected else "保存后独立对象清点中的开关类型或标识不符。")

    def derived(kind, key, col, refs, source_cols, formula, source_formula, expression, unit):
        if any((kind,key,sem) not in lookup for sem in refs):
            add(kind,key,col,record_type="readback_formula",status="缺少回读",unit=unit,
                conversion=expression,error="缺少计算所需的回读项：" + ",".join(refs))
            return
        originals=by_id[kind,key]
        vals=[lookup[kind,key,sem][1] for sem in refs]
        attrs=",".join(v["cls"]+"."+v["attribute"] for v in vals)
        if any(v.get("result")!="通过" for v in vals):
            add(kind,key,col,record_type="readback_formula",status="缺少回读",attribute=attrs,
                unit=unit, conversion=expression,error="公式包含未通过的原生回读。")
            return
        ref=float(originals[col])
        numbers=[float(originals[c]) for c in source_cols]
        ideal=source_formula(*numbers)
        actual=formula(*(float(v["actual"]) for v in vals))
        consistent=source_interval(source_formula,numbers,ref)
        add(kind,key,col,record_type="readback_formula",status="回读换算" if consistent else "交接算术差异",
            object=vals[0]["object"],attribute=attrs,unit=unit,requested=originals[col],actual=actual,
            delta=actual-ref,source_arithmetic_delta=ideal-ref,conversion=expression+
            "；source_arithmetic_delta 单独列出按交接值回算减目标。源表数值按写出程序 .9g 评估末位舍入，原生输入采集精度另见对应回读行。",
            error="" if consistent else "交接表派生值与输入的九位有效数字舍入区间不相交。")

    for (kind,key), row in by_id.items():
        if kind=="line":
            derived(kind,key,"b1_us_per_km",["c1","frequency"],["c_nf_per_km"],
                    lambda c,f:2*math.pi*f*c, lambda c:2*math.pi*50*c/1000,
                    "由回读 μF/km 和频率计算正序电纳；源表按 50 Hz 由 nF/km 换算", "µS/km")
        elif kind=="transformer":
            derived(kind,key,"ukr_percent",["copper_loss","rating"],["pcu_kw","sn_mva"],
                    lambda p,s:p/(10*s),lambda p,s:p/(10*s),
                    "由回读铜损 kW 和容量 MVA 计算 ukr[%] = Pcu/(10×Sn)", "%")
            xr=lambda uk,p,s:math.sqrt((uk/(p/(10*s)))**2-1)
            derived(kind,key,"x_over_r",["impedance","copper_loss","rating"],
                    ["uk_percent","pcu_kw","sn_mva"],xr,xr,"由回读 uk 和 ukr 计算 X/R = √((uk/ukr)²−1)", "1")
        elif kind=="load":
            pf=lambda p,q:p/math.hypot(p,q)
            derived(kind,key,"cos_phi",["rated_p","rated_q"],["p_rated_mw","q_rated_mvar"],pf,pf,
                    "由回读 P、Q 计算 P/√(P²+Q²)", "1")
        elif kind=="motor" and (kind,key,"mechanical_power_kw") not in lookup:
            derived(kind,key,"pn_mech_mw",["apparent_power_kva","rated_pf","efficiency_pct"],
                    ["s_rated_mva","cos_phi","efficiency_percent"],lambda s,p,e:s*p*e/100000,
                    lambda s,p,e:s*p*e/100,"由回读 kVA × 功率因数 × 效率 /100000 计算额定机械有功", "MW")
        elif kind=="earthing_transformer":
            # The user-approved source decomposition derives R0 from the total; here the
            # expected total is separately compared with the independent, persisted four inputs.
            for col,refs in [("seq0_total_r_ohm",["internal_r0","neutral_r"]),
                             ("seq0_total_x_ohm",["internal_x0","neutral_x"])]:
                vals=[lookup.get((kind,key,sem)) for sem in refs]
                ready=all(v and v[1].get("result")=="通过" for v in vals)
                expected=float(row[col])
                actual=float(vals[0][1]["actual"])+3*float(vals[1][1]["actual"]) if ready else None
                add(kind,key,col,record_type="readback_formula",object=vals[0][1]["object"] if ready else "",
                    attribute=" + 3 × ".join(v[1]["cls"]+"."+v[1]["attribute"] for v in vals) if ready else "",
                    requested=expected,actual=actual,delta=actual-expected if ready else None,unit="Ω",
                    status=("回读换算" if actual==expected else "未通过") if ready else "缺少回读",
                    conversion="按用户确认的 ElmNec 零序串联模型，由工作库独立回读计算内部阻抗 + 3 × 中性点阻抗。")

    # Native derived fields independently captured after the database was reopened.
    for obs in raw.get("observations", []):
        kind, key, sem = obs["kind"], obs["id"], obs["semantic"]
        source = by_id.get((kind,key), {})
        optional = {
            ("motor","apparent_power_kva"):("s_rated_mva","kVA"),
            ("line","susceptance_readback"):("b1_us_per_km","µS/km"),
            ("transformer","resistance_readback"):("ukr_percent","%"),
            ("transformer","xr_readback"):("x_over_r",""),
            ("transformer","vector_readback"):("vector_group",""),
        }
        if (kind,sem) not in optional:
            add(kind,key,obs.get("columns",""),record_type="observation",object=obs.get("object",""),
                attribute=obs.get("attribute",""),semantic=sem,unit=obs.get("unit",""),
                actual=obs.get("actual"),status="未通过" if obs.get("error") else "已回读",
                conversion=obs.get("description",""),error=obs.get("error",""))
            continue
        col, unit = optional[kind,sem]
        expected = source.get(col,"")
        actual = obs.get("actual")
        kw = dict(record_type="observation",object=obs.get("object",""),cls=obs.get("cls",""),
                  attribute=obs["attribute"],semantic=sem,unit=obs.get("unit",unit),actual=actual,requested=expected)
        if obs.get("error") or actual is None:
            add(kind,key,col,**kw,status="缺少回读",error=obs.get("error") or "未返回原生派生字段。")
            continue
        if sem=="vector_readback":
            add(kind,key,col,**kw,status="通过" if expected==actual else "未通过",
                conversion="原生派生组别字符串与交接表原文核对。",error="" if expected==actual else "接线组字符串不一致。")
            continue
        if sem=="apparent_power_kva":
            expected=float(expected)*1000
            kw["requested"]=expected
            kw["delta"]=actual-expected
            # TypAsmo computes its rated current and powers in binary32; both the
            # two-stage rounded formula and the all-binary64 expression are compared.
            deps=["mechanical_power_kw","rated_pf","efficiency_pct"]
            inputs=[lookup.get((kind,key,k)) for k in deps]
            if not all(v and v[1].get("result")=="通过" for v in inputs):
                add(kind,key,col,**kw,status="缺少回读",error="缺少可采信的电机机械功率、额定功率因数或效率回读。")
                continue
            mech,pf,eta=[float(v[1]["actual"]) for v in inputs]
            exact=100*mech/eta/pf
            candidates={exact, f32(exact), f32(f32(100*mech/eta)/pf),
                        f32(f32(100*mech)/(f32(eta*pf))), f32(mech/(f32(pf*f32(eta/100))))}
            values=[float(source[c]) for c in ("pn_mech_mw","efficiency_percent","cos_phi")]
            model=lambda m,e,f:m*100/e/f
            consistent=source_interval(model,values,float(source[col]))
            kw["source_arithmetic_delta"]=1000*model(*values)-expected
            equal=actual in candidates and consistent
            add(kind,key,col,**kw,status="派生量已核对" if equal else "未通过",
                conversion="只读 TypAsmo.sgn，单位 kVA；交接 MVA×1000。由回读 pgn×100/effic/cosn 交叉核对，保留单精度中间运算和 CSV .9g 导致的数值差。",
                error="" if equal else "铭牌派生量与回读或源表舍入关系不一致。")
            continue
        target=float(expected)
        kw["delta"]=actual-target
        # The separately reported arithmetic calculation documents CSV-format
        # compatibility. A native derived field is retained even when a difference
        # remains smaller than a display digit; no engineering tolerance is imposed.
        helpers = [d for d in owners[kind,key,col] if d["record_type"]=="readback_formula"]
        checked = next(iter(helpers),None)
        if not checked or checked["status"]!="回读换算":
            add(kind,key,col,**kw,status="缺少回读",error="缺少有效的独立原生输入换算。")
            continue
        def base(semantic):
            return float(lookup[kind,key,semantic][1]["actual"])
        # Each set permits internal binary64 or binary32 rounding of an intermediate
        # scalar. This compares distinct API representations of the same quantity.
        if sem=="susceptance_readback":
            angular=op({2.0},variants(math.pi),operator.mul)
            angular=op(angular,{base("frequency")},operator.mul)
            candidates=op(angular,{base("c1")},operator.mul)
        else:
            den=op({10.0},{base("rating")},operator.mul)
            r=op({base("copper_loss")},den,operator.truediv)
            # Equally, compute R = (P_kW/1000 MVA)/S_MVA*100.
            r.update(op(op(op({base("copper_loss")},{1000.0},operator.truediv),
                               {base("rating")},operator.truediv),{100.0},operator.mul))
            if sem=="resistance_readback":
                candidates=r
            else:
                z={base("impedance")}
                squared=op(z,z,operator.mul)
                xs=op(squared,op(r,r,operator.mul),operator.sub)
                candidates=op({val for x in xs for val in variants(math.sqrt(x))},r,operator.truediv)
                zr=op(z,r,operator.truediv)
                ratios=op(op(zr,zr,operator.mul),{1.0},operator.sub)
                candidates.update(val for x in ratios for val in variants(math.sqrt(x)))
        confirmed=actual in candidates
        add(kind,key,col,**kw,status="派生量已核对" if confirmed else "未通过",
            conversion="原生派生属性与同设备已回读输入的独立换算核对，比较原始数及 IEEE 单精度中间舍入。源表格式 .9g。",
            error="" if confirmed else f"原生派生字段与独立回算 {checked['actual']} 的值尚未对齐。",
            source_arithmetic_delta=checked["source_arithmetic_delta"])



    for note in raw.get("annotations",[]):
        kind,key=note["kind"],note["id"]
        note_cols=columns_of(note["columns"])
        reason=note.get("reason","")
        if reason.startswith("GAP:"):
            add(kind,key,note["columns"],record_type="engineering_input",
                status="待工程输入",conversion=reason[4:].strip(),error=reason[4:].strip())
            continue
        for col in note_cols:
            row=by_id.get((kind,key),{})
            if row.get(col)=="NA":
                status="源表 NA"
            elif col in SCENARIO or ("场景" in reason and "控制" in reason):
                status="方式阶段"
            elif (kind,key,col) in owners:
                status="说明"
            else:
                status="资料列"
            add(kind,key,col,record_type="source_note",status=status,conversion=reason)
    for (kind,key), row in by_id.items():
        for col in row:
            if not owners[kind,key,col]:
                add(kind,key,col,record_type="coverage",status="未映射",error="无参数回读、拓扑证据或不用录入的说明。")

    field_mapping=[]
    for kind,rows in tables.items():
        if not rows:
            continue
        for col in rows[0]:
            evidence=[d for r in rows for d in owners[kind,next(iter(r.values())),col]]
            native=[d for d in evidence if d["record_type"] not in ("source_note","engineering_input","coverage")]
            def joined(parts):
                return " | ".join(dict.fromkeys(str(x) for x in parts if x!=""))
            counts=Counter(d["status"] for d in evidence)
            level="；".join(k for k in ("未通过","待工程输入","缺少回读","未映射","交接算术差异","通过","派生量已核对","已回读","回读换算","方式阶段","源表 NA","资料列") if counts[k])
            field_mapping.append(packed(MAPPING_KEYS,dict(
                kind=kind,columns=col,equipment_count=len(rows),covered_count=sum(
                    any(d["status"]!="未映射" for d in owners[kind,next(iter(r.values())),col]) for r in rows),
                native_fields=joined((d["cls"]+"." if d["cls"] else "")+d["attribute"] for d in native),
                units=joined(d["unit"] for d in native),status=level,status_counts=dict(counts),
                conversion=joined(d["conversion"] for d in evidence),
                source_values=rows[0][col],actual=joined(str(d["actual"]) for d in owners[kind,next(iter(rows[0].values())),col]
                                                       if d["record_type"] not in ("source_note","engineering_input","coverage")))))
    discrepancies=[row for row in details if row["status"] in FAILURES]
    return field_mapping, details, discrepancies

