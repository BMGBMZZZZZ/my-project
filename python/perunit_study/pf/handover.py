"""The handover package for PowerFactory: generate it in memory, self-check it, write it.

``generate`` returns ``{relative path: text}``; :mod:`.selfcheck` runs on
that mapping; ``write`` puts it on disk only if every check passed. The
manifest gives units, sign convention, bases, source commits and the
SHA-256 of every file.
"""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from .. import config as config_module
from .. import e2, provenance
from ..kernel import Kernel
from . import hourly, reference, tables
from .common import NOT_RUN_IN_PF, TOPOLOGY, Inputs, csv_text, fmt, json_text, read_rows
from .reference import CellKey

SCHEMA = "tr4-pf-handover/1"
MAX_REFERENCE_CELLS = 60
MARGIN_CRITERIA = ("source_capacity", "line_loading", "trafo_loading", "voltage", "short_circuit", "peak_current", "capacitor_step")
NO_MARGIN_CRITERIA = ("interlock", "power_flow", "supply", "grounding", "pcc_power_factor")
MODE_AVAILABILITY = {"MINE": "BOTH", "NEW": "NEW_ONLY", "ISLAND": "NONE"}  # the availability a mode is used in without contingency

UNITS = {  # by column suffix
    "_kv": "kV", "_mva": "MVA", "_mw": "MW", "_mvar": "Mvar", "_pu": "p.u.", "_percent": "%", "_km": "km", "_ohm": "Ω",
    "_ohm_per_km": "Ω/km", "_nf_per_km": "nF/km", "_us_per_km": "µS/km", "_ka": "kA", "_degree": "°", "_kw": "kW", "_mm2": "mm²",
    "_c": "°C", "_s": "s", "_h": "h", "_mwp": "MWp",
}

SIGNS = {
    "section_and_hourly_p": "元件有功：发出为正、吸收为负（MW）。负荷、电动机为负；储能放电为正、充电为负；外网下网（从外网取电）为正",
    "reference_sources": "电源与外网 p_mw、q_mvar：向网络注入为正（外网为从外网取用为正）。pf_role = slack 为该电气岛的平衡源（is_reference = 1）：包 0 固定注入潮流中把它设为平衡节点，电压取 reference/bus.csv 该母线的 vm_pu、va_degree；其余在运电源按 p_mw、q_mvar 固定注入。engine_role 为引擎内部角色（离网调压时平衡源记 pq，由母线替身电压源平衡，收敛后替身源出力 ≤ regulator_residual_mva）",
    "reference_loads": "负荷与电动机 p_mw、q_mvar：消耗为正",
    "reference_shunts": "电容器 q_inj_mvar：向网络注入为正",
    "reference_branches": "支路 p_from/q_from：由首端（线路 from_bus、变压器高压侧）流入支路为正；p_to/q_to：由末端流入支路为正；loss = p_from + p_to",
    "powerfactory": "PowerFactory 负荷输入为消耗为正：由本包的发出为正换算时取反（脚本已处理）",
}

BASES = {
    "power_mva": 100.0, "frequency_hz": 50.0,
    "per_unit_voltage": "各母线以其额定电压 vn_kv 为基准（bus.csv）",
    "per_unit_machine": "柴发 x″d、r″、x0、x2 以其额定容量 sn_mva 和 vn_kv 为基准；电动机 lrc、x_lr 以其额定视在功率为基准",
    "short_circuit": "IEC 60909-0:2016 等效电压源法，c_max 1.1、c_min 1.0；κ 方法 C",
    "angle": "每个电气岛以其平衡源为参考（并网为外网 0°）",
}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _parse_text(text: str) -> tuple[bool, str, float | None]:
    status, _, margin = text.partition("|")
    passed = status == "P"
    binding = "" if passed else status.split(":", 1)[-1]
    return passed, binding, float(margin) if margin else None


# ---------------------------------------------------------------- selection

def stored_matrix(inp: Inputs) -> dict[str, dict[str, str]]:
    return {r["scenario"]: r for r in read_rows(inp.results / "e3" / TOPOLOGY / "matrix.csv")}


def select(inp: Inputs, matrix: Mapping[str, Mapping[str, str]], adopted: Mapping[str, tuple[str, dict, dict]]) -> list[tuple[CellKey, list[str]]]:
    """The reference cells and why each was chosen (rules of part 2, item 8, as answered on 2026-12-09)."""
    chosen: dict[str, tuple[CellKey, list[str]]] = {}
    keys = {k.id: k for k in reference.adopted_cells(inp)}
    passing = {cid: v for cid, v in adopted.items() if v[0].startswith("P")}

    def take(key: CellKey, why: str) -> None:
        chosen.setdefault(key.id, (key, []))[1].append(why)

    # 1. each mode of the cover: a passing cell without contingency in the availability it is used in, smallest margin
    for mode_id in inp.cover_modes:
        availability = MODE_AVAILABILITY[inp.modes[mode_id].pcc]
        best = None
        for row in matrix.values():
            if row["event"] != "NONE" or row["availability"] != availability or row["dispatch"] != e2.MATCH:
                continue
            text = row[mode_id] if mode_id in row else row.get(f"{mode_id}*", "")
            passed, _, margin = _parse_text(text)
            if passed and margin is not None and (best is None or (margin, row["section"]) < best[0]):
                best = ((margin, row["section"]), CellKey(row["section"], availability, "NONE", mode_id))
        if best is not None:
            take(best[1], f"mode:{mode_id}")
            continue
        # No passing cell without contingency (T4-M22, M23: Ik max with both main transformers in parallel). The mode is
        # used only after an event: take its passing adopted cell with the smallest margin, and say so.
        found = [(_parse_text(text)[2], cid) for cid, (text, _, _) in passing.items() if keys[cid].mode == mode_id and _parse_text(text)[2] is not None]
        if not found:
            raise ValueError(f"{mode_id}: no passing cell without contingency in {availability}, and no passing adopted cell")
        take(keys[min(found)[1]], f"mode:{mode_id}(no_passing_cell_without_contingency)")
    # 2. each criterion with a margin: the passing adopted cell with the smallest margin of that criterion. Margins are
    # compared as they are written: cells with the same current tie, and the last bits are not to pick one of them.
    for crit in MARGIN_CRITERIA:
        found = [(float(fmt(m[crit])), cid) for cid, (_, m, _) in passing.items() if m.get(crit) is not None]
        if found:
            take(keys[min(found)[1]], f"criterion:{crit}")
    # 3. each event class: a passing adopted cell, the one with the smallest margin
    category = {r["event_id"]: r["category"] for r in inp.event_rows}
    for cat in dict.fromkeys(category.values()):
        found = [(_parse_text(text)[2], cid) for cid, (text, _, _) in passing.items() if category[keys[cid].event] == cat and _parse_text(text)[2] is not None]
        if found:
            take(keys[min(found)[1]], f"event_class:{cat}")
    out = sorted(chosen.values(), key=lambda kv: kv[0].id)
    if len(out) > MAX_REFERENCE_CELLS:
        def margin_of(item):
            k = item[0]
            return _parse_text(matrix[k.scenario][k.mode])[2]
        out = sorted(out, key=margin_of)[:MAX_REFERENCE_CELLS]
    return out


# ---------------------------------------------------------------- reference tables

def _kind(inp: Inputs, eid: str) -> str:
    if eid in inp.network.grids:
        return "grid"
    return inp.network.equipment[eid].kind


def reference_tables(inp: Inputs, solved: Sequence[reference.Solved], why: Mapping[str, list[str]], matrix) -> dict[str, tables.Table]:
    sids = tables.switch_ids(inp)
    trs = [t["id"] for t in inp.data["transformers"]]
    caps = [c["id"] for c in inp.data["capacitors"]]
    cell_cols = ["cell_id", "section", "availability", "event", "mode", "selected_by", "dispatch", "voltage_tier", "verdict", "binding",
                 "margin", "stored_text", "references", "earthing_in_service", "separated", "started", "unserved", "loss_mw", "grid_p_mw",
                 "grid_q_mvar", "regulator_residual_mva", *[f"margin_{c}" for c in MARGIN_CRITERIA], *[f"passed_{c}" for c in (*MARGIN_CRITERIA, *NO_MARGIN_CRITERIA)]]
    out = {k: [] for k in ("cells", "bus", "branch", "source", "load", "shunt", "state")}
    vn = {r["bus_id"]: r["vn_kv"] for r in tables.bus_table(inp)[1]}
    for s in solved:
        k, snap, rec = s.key, s.snapshot, s.cell.record
        text = e2.cell_text(s.cell)
        passed, binding, margin = _parse_text(text)
        verdicts = {v.criterion: v for v in s.cell.verdicts}
        out["cells"].append({
            "cell_id": k.id, "section": k.section, "availability": k.availability, "event": k.event, "mode": k.mode,
            "selected_by": ";".join(why[k.id]), "dispatch": e2.MATCH if s.matched else e2.MISMATCH, "voltage_tier": s.tier,
            "verdict": "P" if passed else "F", "binding": binding or "-", "margin": margin, "stored_text": matrix[k.scenario][k.mode],
            "references": rec["references"] or "-", "earthing_in_service": rec["earthing_in_service"] or "-", "separated": rec["separated"] or "-",
            "started": rec["started"] or "-", "unserved": rec["unserved"] or "-", "loss_mw": rec["loss_mw"],
            "grid_p_mw": rec["grid_p_mw"], "grid_q_mvar": rec["grid_q_mvar"],
            "regulator_residual_mva": max((math.hypot(p, q) for p, q in s.result.regulator_pq.values()), default=0.0),
            **{f"margin_{c}": (verdicts[c].margin if c in verdicts and verdicts[c].evaluated else None) for c in MARGIN_CRITERIA},
            **{f"passed_{c}": (verdicts[c].passed if c in verdicts and verdicts[c].evaluated else None) for c in (*MARGIN_CRITERIA, *NO_MARGIN_CRITERIA)},
        })
        for bus, b in snap["buses"].items():
            out["bus"].append({"cell_id": k.id, "bus_id": bus, "energized": b["energized"], "vm_pu": b["vm_pu"], "va_degree": b["va_degree"],
                               "u_kv": b["vm_pu"] * vn[bus]})
        for br, b in snap["branches"].items():
            out["branch"].append({"cell_id": k.id, "branch_id": br, "type": "line" if b["type"] == "line" else "transformer",
                                  "in_service": b["in_service"], "carries": b["carries"], "p_from_mw": b["p_from_mw"], "q_from_mvar": b["q_from_mvar"],
                                  "p_to_mw": b["p_to_mw"], "q_to_mvar": b["q_to_mvar"], "i_from_ka": b["i_from_ka"], "i_to_ka": b["i_to_ka"],
                                  "loading_percent": b["loading_percent"], "loss_mw": b["pl_mw"], "tap_pos": b["tap_pos"]})
        refs = set((rec["references"] or "").split(";"))
        for src, v in snap["sources"].items():
            out["source"].append({"cell_id": k.id, "source_id": src, "kind": _kind(inp, src), "engine_role": v["role"],
                                  "pf_role": "slack" if src in refs else ("off" if v["role"] == "off" else "pq"),
                                  "p_mw": v["p_mw"], "q_mvar": v["q_mvar"], "is_reference": src in refs})
        for ld, v in snap["loads"].items():
            out["load"].append({"cell_id": k.id, "load_id": ld, "kind": v["table"], "in_service": v["in_service"], "p_mw": v["p_mw"], "q_mvar": v["q_mvar"]})
        for cap, v in snap["shunts"].items():
            out["shunt"].append({"cell_id": k.id, "cap_id": cap, "in_service": v["in_service"], "q_inj_mvar": v["q_inj_mvar"]})
        out["state"].append({"cell_id": k.id, **{sid: bool(snap["switches"][sid]) for sid in sids},
                             **{f"{t}_tap": int(snap["taps"][t]) for t in trs}, **{f"{c}_in": bool(snap["capacitors"][c]) for c in caps}})
    cols = {
        "cells": cell_cols,
        "bus": ["cell_id", "bus_id", "energized", "vm_pu", "va_degree", "u_kv"],
        "branch": ["cell_id", "branch_id", "type", "in_service", "carries", "p_from_mw", "q_from_mvar", "p_to_mw", "q_to_mvar", "i_from_ka",
                   "i_to_ka", "loading_percent", "loss_mw", "tap_pos"],
        "source": ["cell_id", "source_id", "kind", "engine_role", "pf_role", "p_mw", "q_mvar", "is_reference"],
        "load": ["cell_id", "load_id", "kind", "in_service", "p_mw", "q_mvar"],
        "shunt": ["cell_id", "cap_id", "in_service", "q_inj_mvar"],
        "state": ["cell_id", *sids, *[f"{t}_tap" for t in trs], *[f"{c}_in" for c in caps]],
    }
    return {name: (cols[name], rows) for name, rows in out.items()}


def short_circuit_tables(inp: Inputs, kernel: Kernel, found) -> dict[str, tables.Table]:
    modes = inp.cover_modes
    mins = reference.ik_min(inp, kernel, modes)
    vn = inp.network.vn_kv
    rows_max, rows_min = [], []
    for ev in inp.events:
        for m in modes:
            hi, lo = found[(m, ev.id)], mins[(m, ev.id)]
            allowed = not hi.violations
            buses = sorted(set(hi.ik_ka) | set(hi.converter_fed) | set(hi.converter_mva))
            if not allowed:
                rows_max.append({"mode_id": m, "event_id": ev.id, "bus_id": "-", "vn_kv": None, "allowed": False, "violations": ";".join(hi.violations),
                                 "ik_max_ka": None, "ip_max_ka": None, "converter_fed": None, "converter_bound_ka": None, "converter_mva": None})
            for b in buses:
                rows_max.append({"mode_id": m, "event_id": ev.id, "bus_id": b, "vn_kv": vn[b], "allowed": True, "violations": "-",
                                 "ik_max_ka": hi.ik_ka.get(b), "ip_max_ka": hi.ip_ka.get(b), "converter_fed": b in hi.converter_fed,
                                 "converter_bound_ka": hi.converter_bound_ka.get(b), "converter_mva": hi.converter_mva.get(b)})
            if lo.violations:
                rows_min.append({"mode_id": m, "event_id": ev.id, "bus_id": "-", "vn_kv": None, "allowed": False, "violations": ";".join(lo.violations),
                                 "ik_min_sources_ka": None, "converter_sum_ka": None, "converter_mva_attached": None})
            for b in sorted(set(lo.ik_sources_ka) | set(lo.converter_ka)):
                rows_min.append({"mode_id": m, "event_id": ev.id, "bus_id": b, "vn_kv": vn[b], "allowed": True, "violations": "-",
                                 "ik_min_sources_ka": lo.ik_sources_ka.get(b), "converter_sum_ka": lo.converter_ka.get(b),
                                 "converter_mva_attached": lo.converter_mva.get(b)})
    return {
        "sc_max": (["mode_id", "event_id", "bus_id", "vn_kv", "allowed", "violations", "ik_max_ka", "ip_max_ka", "converter_fed",
                    "converter_bound_ka", "converter_mva"], rows_max),
        "sc_min": (["mode_id", "event_id", "bus_id", "vn_kv", "allowed", "violations", "ik_min_sources_ka", "converter_sum_ka",
                    "converter_mva_attached"], rows_min),
    }


def adopted_table(adopted: Mapping[str, tuple[str, dict, dict]], matrix) -> tables.Table:
    cols = ["cell_id", "stored_text", "recomputed_text", *[f"margin_{c}" for c in MARGIN_CRITERIA]]
    rows = []
    for cid in sorted(adopted):
        k = CellKey.parse(cid)
        text, m, _ = adopted[cid]
        rows.append({"cell_id": cid, "stored_text": matrix[k.scenario][k.mode], "recomputed_text": text, **{f"margin_{c}": m.get(c) for c in MARGIN_CRITERIA}})
    return cols, rows


# ---------------------------------------------------------------- package

NULLABLE = {  # columns where NA is a value, with its meaning
    "build/line.csv": {"sc_end_temperature_c": "源数据无"},
    "build/transformer.csv": {c: "无载调压变压器无此项" for c in ("tap_side", "tap_neutral", "tap_min", "tap_max", "tap_step_percent",
                                                          "oltc_controlled_bus", "oltc_target_vm_pu", "oltc_deadband_pu", "oltc_parallel",
                                                          "oltc_blocked_when")},
    "build/static_generator.csv": {"switch": "无单独断路器（经集电线路断路器）", "q_min_mvar": "源数据无", "q_max_mvar": "源数据无",
                                   "island_voltage_target_pu": "光伏不构网", "island_q_sharing": "光伏不构网", "droop_percent": "光伏不参与下垂"},
    "build/synchronous_machine.csv": {"x2_pu": "源数据无"},
    "build/shunt.csv": {"switch": "无单独断路器"},
    "build/switch.csv": {"other_bus": "元件开关", "element": "母线—母线开关"},
    "limits.csv": {"lower": "无下限", "upper": "无上限"},
    "reference/cells.csv": {"margin": "不通过且无裕度", **{f"margin_{c}": "该判据未评估" for c in MARGIN_CRITERIA},
                            **{f"passed_{c}": "该判据未评估" for c in (*MARGIN_CRITERIA, *NO_MARGIN_CRITERIA)},
                            "grid_p_mw": "离网", "grid_q_mvar": "离网"},
    "reference/bus.csv": {"vm_pu": "母线不带电", "va_degree": "母线不带电", "u_kv": "母线不带电"},
    "reference/branch.csv": {c: "支路不带电流" for c in ("p_from_mw", "q_from_mvar", "p_to_mw", "q_to_mvar", "i_from_ka", "i_to_ka",
                                                        "loading_percent", "loss_mw")} | {"tap_pos": "线路"},
    "reference/sc_max.csv": {c: "该方式在该事故后不允许，或该母线无此项" for c in ("vn_kv", "ik_max_ka", "ip_max_ka", "converter_fed",
                                                                          "converter_bound_ka", "converter_mva")},
    "reference/sc_min.csv": {c: "该方式在该事故后不允许，或该母线无此项" for c in ("vn_kv", "ik_min_sources_ka", "converter_sum_ka",
                                                                          "converter_mva_attached")},
    "reference/adopted_margins.csv": {f"margin_{c}": "该判据未评估" for c in MARGIN_CRITERIA},
}


def _units(columns: Sequence[str]) -> dict[str, str]:
    out = {}
    for c in columns:
        for suffix in sorted(UNITS, key=len, reverse=True):
            if c.endswith(suffix):
                out[c] = UNITS[suffix]
                break
    return out


def generate(inp: Inputs, *, processes: int = 1, adopted: Mapping[str, tuple[str, dict, dict]] | None = None) -> tuple[dict[str, str], dict[str, Any]]:
    """The package as ``{relative path: text}``, and what the self-check needs beside it."""
    files: dict[str, tables.Table] = {}
    built = {name: fn(inp) for name, fn in tables.BUILD_TABLES.items()}
    for name, table in built.items():
        files[f"build/{name}.csv"] = table
    files["build_checklist.csv"] = tables.checklist(inp, built)
    files["modes.csv"] = tables.mode_table(inp)
    files["contingencies.csv"] = tables.contingency_table(inp)
    files["post_actions.csv"] = tables.post_action_table(inp)
    files["sections.csv"] = tables.section_table(inp)
    files["motor_start_states.csv"] = tables.motor_start_table(inp)
    hcols, hrows, hinfo = hourly.year(inp, tables.ELEMENTS)
    files["hourly/element_p_y0001.csv"] = (hcols, hrows)
    files["limits.csv"] = tables.limit_table(inp)

    kernel = Kernel.from_cases(inp.cases)
    found = reference.short_circuit(inp, kernel)
    matrix = stored_matrix(inp)
    if adopted is None:
        adopted = reference.margins(inp, reference.adopted_cells(inp), processes=processes)
    files["reference/adopted_margins.csv"] = adopted_table(adopted, matrix)
    picked = select(inp, matrix, adopted)
    solved = reference.solve_cells(inp, [k for k, _ in picked], kernel=kernel, found=found)
    why = {k.id: w for k, w in picked}
    for name, table in reference_tables(inp, solved, why, matrix).items():
        files[f"reference/{name}.csv"] = table
    for name, table in short_circuit_tables(inp, kernel, found).items():
        files[f"reference/{name}.csv"] = table
    files["sc_generator_choices.csv"] = tables.sc_choice_table(inp)

    texts = {path: csv_text(cols, rows) for path, (cols, rows) in files.items()}
    texts["manifest.json"] = json_text(manifest(inp, files, texts, hinfo, picked))
    return texts, {"solved": solved, "picked": picked, "adopted": adopted}


def manifest(inp: Inputs, files: Mapping[str, tables.Table], texts: Mapping[str, str], hinfo: Mapping[str, Any], picked) -> dict[str, Any]:
    root = provenance.repository()
    case_files = [inp.topology_dir / n for n in ("network.json", "modes.csv", "n1.csv")] + [inp.cases / "projects/tr4/topology-study/topologies/grid_availability.json"]
    sec_root = inp.sections_root / "projects" / "tr4"
    section_files = [sec_root / "out" / n for n in ("tr4_element_P.csv", "tr4_sections.csv", "feeder_map.csv", "tr4_motor_start.csv")] + \
                    [sec_root / "input" / "p_curves.csv", sec_root / "source" / "TR4_load_8760_v0_2.csv", sec_root / "allocation.json"]
    result_files = [inp.results / "e3" / TOPOLOGY / n for n in ("matrix.csv", "ik_max.csv", "ik_min.csv")] + \
                   [inp.results / "e4" / TOPOLOGY / n for n in ("cover.csv", "criteria_table.csv", "motor_start.csv")]
    return {
        "schema": SCHEMA,
        "topology": TOPOLOGY,
        "powerfactory": {"version": "2024", "status": NOT_RUN_IN_PF},
        "units": UNITS,
        "sign_convention": SIGNS,
        "bases": BASES,
        "na": "NA = 无此项（每个文件允许出现 NA 的列见 files.<文件>.nullable）；空白单元格不允许",
        "booleans": "1 = 是 / 合 / 带电，0 = 否 / 分 / 不带电",
        "sources": {
            "cases": {"commit": provenance.git_commit(inp.cases), "files": provenance.hash_files(inp.cases, case_files)},
            "typical_operation_section": {"commit": provenance.git_commit(inp.sections_root), "files": provenance.hash_files(inp.sections_root, section_files)},
            "formal_results": {"files": provenance.hash_files(root, result_files) if root else {}},
            "study_layer": provenance.basis(root),
            "config_version": inp.config.get("version"),
            "versions": provenance.versions(),
        },
        "rules": {
            "hourly": {"source": "第 2 步适配副本 input/p_curves.csv 的 Y0001 组；allocation.json 均分；split_motor.py 的电动机拆分（MOTOR_I = P_motor_1_kw、MOTOR_II = P_motor_2_kw）；"
                                  "每小时方式 = 判据表无事故首选方式（STATE G → BOTH，I → NONE）（2026-12-09 答复）", **hinfo},
            "reference_selection": {
                "mode": "覆盖集每个方式在其使用的外网状态（MINE→BOTH、NEW→NEW_ONLY、ISLAND→NONE）下、无事故、断面与外网状态匹配、通过的格子中，正式矩阵裕度最小的一个；"
                        "没有这样的格子时（T4-M22、M23 无事故时 10 kV 母联合位、两台主变并列，Ik max 不通过），改取该方式在判据表采用格子中裕度最小的通过格子，标 no_passing_cell_without_contingency",
                "criterion": f"判据表采用的格子（{len(reference.adopted_cells(inp))} 个，首选方式 × 42 张断面）中，该判据裕度最小的通过格子；无裕度的判据 {list(NO_MARGIN_CRITERIA)} 不单独选格",
                "event_class": "判据表采用的格子中，每类事故（正常、元件 N-1、母线故障）裕度最小的通过格子",
                "limit": f"去重后超过 {MAX_REFERENCE_CELLS} 个时取裕度最小的 {MAX_REFERENCE_CELLS} 个",
                "chosen": {k.id: w for k, w in picked},
            },
            "contingencies": "formal = cases n1.csv 的 11 个事故（框架 4.1）；supplementary = 框架外补充（集电线路、箱变各一回停运），只记录不判定，无引擎参考结果",
            "post_actions": "引擎 topology.analyse 的自动动作（框架 4.2、7.4）；事故前无柴发出力",
            "modes": "e4 覆盖集 5 个方式；开关位为全部投运、联锁动作后的状态；柴发断路器随出力",
        },
        "files": {
            path: {"sha256": _sha(texts[path]), "rows": len(rows), "columns": list(cols), "units": _units(cols), "nullable": NULLABLE.get(path, {})}
            for path, (cols, rows) in sorted(files.items())
        },
    }


def write(texts: Mapping[str, str], out: str | Path) -> None:
    out = Path(out)
    for path, text in texts.items():
        target = out / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")


def read(directory: str | Path) -> dict[str, str]:
    """A written package, ``{relative path: text}`` (the self-check report left out)."""
    directory = Path(directory)
    return {p.relative_to(directory).as_posix(): p.read_text(encoding="utf-8") for p in sorted(directory.rglob("*"))
            if p.is_file() and not p.name.startswith("SELFCHECK")}


def default_config() -> dict[str, Any]:
    return config_module.load()


def finite(x: Any) -> bool:
    return isinstance(x, (int, float)) and not (isinstance(x, float) and math.isnan(x))
