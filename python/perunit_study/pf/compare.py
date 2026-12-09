"""Part 6: the PowerFactory exports beside the engine's results.

Side-by-side tables only: every key of either side is one row, the engine's
value and PowerFactory's value in adjacent columns, and their signed
difference ``pf - engine`` where both are numbers. There is no tolerance,
no pass/fail and no conclusion: reading the tables is left to the engineer
(report template, steps 5-8).

The PowerFactory side is whatever CSV files the scripts of
``docs/study/powerfactory/scripts`` wrote, with the column names of
``pf_interface.json`` "exports". 未在 PowerFactory 中运行过: these scripts
have never run in PowerFactory, and this tool was tested only on fake
exports.

Tables
  pkg0_bus / pkg0_branch / pkg0_source / pkg0_summary
      the reference cells (reference/*.csv of the handover) against pkg0.
  pkg2_cells
      the adopted cells of the survival matrix (reference/adopted_margins.csv,
      i.e. e3/T4/matrix.csv at the criteria table's preferred modes) against
      pkg2: per cell the engine's verdict text and margins beside
      PowerFactory's convergence, extreme station bus voltages, highest line
      and transformer loadings and the violations it reported.
  pkg4_sc_max / pkg4_sc_min
      the engine's short-circuit scan per bus (reference/sc_max.csv,
      reference/sc_min.csv) against pkg4's envelope, three-phase fault, IEC
      60909-2016.
  pkg7_motor
      e4/T4/motor_start.csv against pkg7.
pkg1, pkg3, pkg5, pkg6 have no engine counterpart and are not paired.
"""

from __future__ import annotations

import csv
import io
import json
import math
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from . import handover as handover_module
from .common import NOT_RUN_IN_PF, TOPOLOGY, csv_text

INTERFACE = Path("docs/study/powerfactory/scripts/pf_interface.json")
SC_FAULT = "3psc"  # pf_interface.json options.short_circuit.fault_types key of the three-phase fault
SC_METHOD = "IEC60909-2016"


class ExportError(ValueError):
    """A PowerFactory export whose header is not the one of pf_interface.json."""


# ---------------------------------------------------------------- reading

def _rows(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


def _num(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return None if isinstance(v, float) and math.isnan(v) else float(v)
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) else x


def export_columns(interface: Path) -> dict[str, list[str]]:
    data = json.loads(Path(interface).read_text(encoding="utf-8"))
    return {k: v for k, v in data["exports"].items() if not k.startswith("_")}


def read_exports(directory: Path, columns: Mapping[str, Sequence[str]]) -> dict[str, list[dict[str, str]] | None]:
    """Every export file of the interface: its rows, or None when the file is absent. A wrong header raises."""
    out: dict[str, list[dict[str, str]] | None] = {}
    bad = []
    for name, cols in columns.items():
        path = Path(directory) / name
        if not path.is_file():
            out[name] = None
            continue
        text = path.read_text(encoding="utf-8-sig")
        header = next(csv.reader(io.StringIO(text)), [])
        if header != list(cols):
            missing = [c for c in cols if c not in header]
            extra = [c for c in header if c not in cols]
            bad.append(f"{name}: 缺列 {missing}，多列 {extra}" if missing or extra else f"{name}: 列顺序与 pf_interface.json 不同")
            continue
        out[name] = _rows(text)
    if bad:
        raise ExportError("PowerFactory 导出的列名与 pf_interface.json exports 不一致：\n" + "\n".join(bad))
    return out


# ---------------------------------------------------------------- pairing

def side_by_side(key_cols: Sequence[str], engine: Mapping[tuple, Mapping[str, Any]], pf: Mapping[tuple, Mapping[str, Any]],
                 pairs: Sequence[tuple[str, str, str]], engine_only: Sequence[str] = (), pf_only: Sequence[str] = ()) -> tuple[list[str], list[dict]]:
    """Outer join on the key. pairs: (name, engine column, pf column) -> engine_<name>, pf_<name>, diff_<name> = pf - engine."""
    cols = list(key_cols) + ["in_engine", "in_pf"]
    for name, _, _ in pairs:
        cols += [f"engine_{name}", f"pf_{name}", f"diff_{name}"]
    cols += [f"engine_{c}" for c in engine_only] + [f"pf_{c}" for c in pf_only]
    rows = []
    for key in sorted(set(engine) | set(pf), key=lambda k: tuple(str(x) for x in k)):
        e, p = engine.get(key), pf.get(key)
        row: dict[str, Any] = dict(zip(key_cols, key))
        row["in_engine"], row["in_pf"] = e is not None, p is not None
        for name, ec, pc in pairs:
            ev = e.get(ec) if e is not None else None
            pv = p.get(pc) if p is not None else None
            en, pn = _num(ev), _num(pv)
            row[f"engine_{name}"] = ev
            row[f"pf_{name}"] = pv
            row[f"diff_{name}"] = pn - en if en is not None and pn is not None else None
        for c in engine_only:
            row[f"engine_{c}"] = e.get(c) if e is not None else None
        for c in pf_only:
            row[f"pf_{c}"] = p.get(c) if p is not None else None
        rows.append(row)
    return cols, rows


def _index(rows: Iterable[Mapping[str, Any]], key: Callable[[Mapping[str, Any]], tuple]) -> dict[tuple, Mapping[str, Any]]:
    """Rows by key; a key met twice keeps its first row and the duplicate is reported in the summary."""
    out: dict[tuple, Mapping[str, Any]] = {}
    for r in rows:
        out.setdefault(key(r), r)
    return out


def _duplicates(rows: Iterable[Mapping[str, Any]], key: Callable[[Mapping[str, Any]], tuple]) -> int:
    seen, dup = set(), 0
    for r in rows:
        k = key(r)
        dup += k in seen
        seen.add(k)
    return dup


# ---------------------------------------------------------------- the tables

def pkg0_tables(ref: Mapping[str, str], ex) -> dict[str, tuple]:
    out = {}
    specs = [
        ("pkg0_bus", "reference/bus.csv", "pkg0_bus.csv", ("cell_id", "bus_id"),
         [("vm_pu", "vm_pu", "vm_pu"), ("va_degree", "va_degree", "va_degree"), ("u_kv", "u_kv", "u_kv")], ["energized"]),
        ("pkg0_branch", "reference/branch.csv", "pkg0_branch.csv", ("cell_id", "branch_id"),
         [(c, c, c) for c in ("p_from_mw", "q_from_mvar", "p_to_mw", "q_to_mvar", "i_from_ka", "i_to_ka", "loading_percent", "loss_mw")],
         ["type", "in_service", "tap_pos"]),
        ("pkg0_source", "reference/source.csv", "pkg0_source.csv", ("cell_id", "source_id"),
         [("p_mw", "p_mw", "p_mw"), ("q_mvar", "q_mvar", "q_mvar")], ["kind", "pf_role", "is_reference"]),
        ("pkg0_summary", "reference/cells.csv", "pkg0_summary.csv", ("cell_id",),
         [("loss_mw", "loss_mw", "loss_mw")], ["verdict", "binding", "margin", "regulator_residual_mva"]),
    ]
    for name, ref_file, pf_file, keys, pairs, engine_only in specs:
        e_rows = _rows(ref[ref_file])
        k = lambda r, keys=keys: tuple(r[c] for c in keys)
        pf_rows = ex.get(pf_file)
        pf_only = ["converged"] if name == "pkg0_summary" else []
        out[name] = (*side_by_side(keys, _index(e_rows, k), _index(pf_rows or [], k), pairs, engine_only, pf_only),
                     pf_rows is not None, {pf_file: _duplicates(pf_rows or [], k)})
    return out


def pkg2_table(ref: Mapping[str, str], ex) -> tuple:
    """The adopted cells against pkg2, aggregated per (section, mode, event)."""
    station = {r["bus_id"] for r in _rows(ref["build/bus.csv"]) if r["role"] == "station_main"}
    lines = {r["line_id"] for r in _rows(ref["build/line.csv"])}
    trafos = {r["tr_id"] for r in _rows(ref["build/transformer.csv"])}
    engine = {}
    for r in _rows(ref["reference/adopted_margins.csv"]):
        scenario, mode = r["cell_id"].split("@")
        section, availability, event = scenario.split("|")
        verdict, _, margin = r["stored_text"].partition("|")
        engine[(section, mode, event, availability)] = {"text": r["stored_text"], "verdict": verdict.split(":")[0],
                                                        "binding": verdict.split(":")[1] if ":" in verdict else "-", "margin": margin or None,
                                                        **{k: v for k, v in r.items() if k.startswith("margin_")}}
    cases = ex.get("pkg2_cases.csv")
    pf: dict[tuple, dict[str, Any]] = {}
    if cases is not None:
        k3 = lambda r: (r["section_id"], r["mode_id"], r["event_id"])
        for r in cases:
            pf[k3(r)] = {"converged": r["converged"], "loss_mw": r["loss_mw"], "grid_p_mw": r["grid_p_mw"], "grid_q_mvar": r["grid_q_mvar"],
                         "vm_min_station_pu": None, "vm_min_bus": None, "vm_max_station_pu": None, "vm_max_bus": None,
                         "line_loading_max_percent": None, "line_max": None, "trafo_loading_max_percent": None, "trafo_max": None,
                         "violations": 0, "violation_list": ""}

        def slot(r):
            return pf.setdefault(k3(r), {"converged": None, "violations": 0, "violation_list": ""})

        for r in ex.get("pkg2_bus.csv") or []:
            v = _num(r["vm_pu"])
            if r["bus_id"] not in station or v is None:
                continue
            s = slot(r)
            if s.get("vm_min_station_pu") is None or v < s["vm_min_station_pu"]:
                s["vm_min_station_pu"], s["vm_min_bus"] = v, r["bus_id"]
            if s.get("vm_max_station_pu") is None or v > s["vm_max_station_pu"]:
                s["vm_max_station_pu"], s["vm_max_bus"] = v, r["bus_id"]
        for r in ex.get("pkg2_branch.csv") or []:
            v = _num(r["loading_percent"])
            if v is None:
                continue
            s = slot(r)
            for pool, col, who in ((lines, "line_loading_max_percent", "line_max"), (trafos, "trafo_loading_max_percent", "trafo_max")):
                if r["branch_id"] in pool and (s.get(col) is None or v > s[col]):
                    s[col], s[who] = v, r["branch_id"]
        for r in ex.get("pkg2_violations.csv") or []:
            s = slot(r)
            s["violations"] += 1
            s["violation_list"] = (s["violation_list"] + " " if s["violation_list"] else "") + f"{r['element_id']}:{r['quantity']}={r['value']}"
    # one PowerFactory calculation serves every availability of the same (section, mode, event)
    pf_by_avail = {}
    for (section, mode, event, availability) in engine:
        if (section, mode, event) in pf:
            pf_by_avail[(section, mode, event, availability)] = pf[(section, mode, event)]
    paired = {k[:3] for k in engine}
    for k, v in pf.items():
        if k not in paired:
            pf_by_avail[(*k, "-")] = v  # supplementary events and cells outside the adopted set: PowerFactory only
    margin_cols = [c for c in (next(iter(engine.values())) if engine else {}) if c.startswith("margin_")]
    cols, rows = side_by_side(("section_id", "mode_id", "event_id", "availability"), engine, pf_by_avail, [],
                              ["text", "verdict", "binding", "margin", *margin_cols],
                              ["converged", "loss_mw", "grid_p_mw", "grid_q_mvar", "vm_min_station_pu", "vm_min_bus", "vm_max_station_pu",
                               "vm_max_bus", "line_loading_max_percent", "line_max", "trafo_loading_max_percent", "trafo_max",
                               "violations", "violation_list"])
    dup = _duplicates(cases or [], lambda r: (r["section_id"], r["mode_id"], r["event_id"]))
    return cols, rows, cases is not None, {"pkg2_cases.csv": dup}


def pkg4_tables(ref: Mapping[str, str], ex) -> dict[str, tuple]:
    env = ex.get("pkg4_envelope.csv")
    k = lambda r: (r["mode_id"], r["event_id"], r["bus_id"])
    out = {}
    for name, ref_file, case, pairs, engine_only in (
        ("pkg4_sc_max", "reference/sc_max.csv", "max", [("ik_ka", "ik_max_ka", "ik_ka"), ("ip_ka", "ip_max_ka", "ip_ka")],
         ["vn_kv", "allowed", "violations", "converter_fed", "converter_bound_ka", "converter_mva"]),
        ("pkg4_sc_min", "reference/sc_min.csv", "min", [("ik_ka", "ik_min_sources_ka", "ik_ka")],
         ["vn_kv", "allowed", "violations", "converter_sum_ka", "converter_mva_attached"]),
    ):
        pf_rows = [r for r in env or [] if r["case"] == case and r["fault_type"] == SC_FAULT and r["method"] == SC_METHOD]
        out[name] = (*side_by_side(("mode_id", "event_id", "bus_id"), _index(_rows(ref[ref_file]), k), _index(pf_rows, k), pairs, engine_only),
                     env is not None, {"pkg4_envelope.csv": _duplicates(pf_rows, k)})
    return out


def pkg7_table(results: Path, ref: Mapping[str, str], ex) -> tuple:
    cover = {r["mode_id"] for r in _rows(ref["reference/sc_max.csv"])}  # the cover modes
    path = Path(results) / "e4" / TOPOLOGY / "motor_start.csv"
    engine = {}
    if path.is_file():
        for r in _rows(path.read_text(encoding="utf-8")):
            state, availability, _ = r["scenario"].split("|")
            if r["mode"] in cover:
                engine[(state, r["mode"], availability)] = r
    pf_rows = ex.get("pkg7_motor.csv")
    pf = {}
    for r in pf_rows or []:
        hits = [k for k in engine if k[:2] == (r["state_id"], r["mode_id"])]
        for key in hits or [(r["state_id"], r["mode_id"], "-")]:
            pf[key] = r
    cols, rows = side_by_side(("state_id", "mode_id", "availability"), engine, pf,
                              [("vm_before_pu", "vm_before_pu", "vm_before_pu"), ("vm_during_pu", "vm_during_pu", "vm_during_pu")],
                              ["motor", "passed", "binding", "margin", "taps", "capacitors_in"], ["motor_id", "bus_id", "i_start_ka"])
    return cols, rows, pf_rows is not None, {"pkg7_motor.csv": _duplicates(pf_rows or [], lambda r: (r["state_id"], r["mode_id"]))}


# ---------------------------------------------------------------- run

def tables(handover: Path, results: Path, exports: Path, interface: Path = INTERFACE) -> dict[str, tuple]:
    ref = handover_module.read(handover)
    ex = read_exports(exports, export_columns(interface))
    out = {}
    out.update(pkg0_tables(ref, ex))
    out["pkg2_cells"] = pkg2_table(ref, ex)
    out.update(pkg4_tables(ref, ex))
    out["pkg7_motor"] = pkg7_table(results, ref, ex)
    return out


def _status(cols, rows, present) -> str:
    if not present:
        return "no_export"
    if not any(r["in_pf"] for r in rows):
        return "export_without_matching_rows"
    return "side_by_side"


def run(handover: Path, results: Path, exports: Path, out: Path, interface: Path = INTERFACE) -> dict[str, Any]:
    """Writes out/<table>.csv and out/COMPARE.md; returns {"tables": {name: {"rows", "status", ...}}}."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {"not_run_in_pf": NOT_RUN_IN_PF, "tables": {}}
    md = ["# PowerFactory 导出与引擎结果并排对照（第六部分）", "",
          f"> {NOT_RUN_IN_PF}：PowerFactory 侧的数据是脚本导出的 CSV，脚本本身未在 PowerFactory 中运行过；本表不设容差、不下结论。", "",
          f"- 交接包：`{handover}`", f"- 引擎结果：`{results}`", f"- PowerFactory 导出：`{exports}`", "",
          "| 表 | 行数 | 仅引擎 | 仅 PF | 两侧都有 | PF 导出重复键 | 状态 |", "| --- | --- | --- | --- | --- | --- | --- |"]
    for name, (cols, rows, present, dups) in tables(handover, results, exports, interface).items():
        (out / f"{name}.csv").write_text(csv_text(cols, [{c: r.get(c) for c in cols} for r in rows]), encoding="utf-8")
        both = sum(1 for r in rows if r["in_engine"] and r["in_pf"])
        only_e = sum(1 for r in rows if r["in_engine"] and not r["in_pf"])
        only_p = sum(1 for r in rows if r["in_pf"] and not r["in_engine"])
        status = _status(cols, rows, present)
        summary["tables"][name] = {"rows": len(rows), "both": both, "engine_only": only_e, "pf_only": only_p,
                                   "pf_duplicate_keys": sum(dups.values()), "status": status}
        md.append(f"| `{name}.csv` | {len(rows)} | {only_e} | {only_p} | {both} | {sum(dups.values())} | {status} |")
    md += ["", "状态：`no_export` = 没有这份 PowerFactory 导出；`export_without_matching_rows` = 有导出但没有一行与引擎的键对上；"
           "`side_by_side` = 已并排。`diff_*` = PF 值 − 引擎值，仅为算术差，不是判定。", "",
           "pkg1、pkg3、pkg5、pkg6 没有引擎侧对应结果，不做并排。pkg4 只并排三相短路、IEC 60909-2016 的包络；其余故障类型与完全法只在 PF 导出中。", ""]
    (out / "COMPARE.md").write_text("\n".join(md), encoding="utf-8")
    (out / "compare.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return summary
