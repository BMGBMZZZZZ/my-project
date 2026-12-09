"""The five checks a handover package must pass before it is written (part 4).

1. re-solve: the reference cells solved again give the stored verdicts, margins and network results;
2. read-back: a network built from the package alone (pandapower), with the fixed injections of each
   reference cell, gives the stored voltages and flows;
3. physics: every island balances, taps lie in range, sources within their ratings, the reference
   source of each island is the one the formal results use;
4. rules: switch positions follow the modes and the post-contingency actions, no interlock is
   violated, the earthing rule holds, the actions are those of the framework, the cells pass;
5. consistency: every ID referenced exists, IDs are unique, no blank cell, NA only where allowed,
   the hourly curves have 8,760 one-hour steps in the units and signs of the manifest.

The checks read the package as text, so the same code checks a package in
memory before it is written and a package on disk in CI. Tolerances below
belong to this self-check only; the comparison with PowerFactory (part 6)
has none.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Mapping, Sequence

TOL = {
    "margin": 1e-7,  # re-solve against stored margins (CSV keeps 9 significant digits)
    "vm_pu": 1e-6, "va_degree": 1e-4, "ka": 1e-6,  # read-back and re-solve of network results
    "flow": 5e-4,  # MW, Mvar: off grid the engine's stand-in regulators keep up to controls.island_bess_regulation.tolerance_mva (1e-4) per bus
    "balance_mw": 1e-3,  # island balance: stand-in regulators may hold up to tolerance_mva of the regulation loop
    "rating": 1e-9,
}


@dataclass
class Check:
    name: str
    title: str
    findings: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return not self.findings


def rows(texts: Mapping[str, str], path: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(texts[path])))


def num(x: str) -> float:
    return math.nan if x == "NA" else float(x)


def _close(a: float, b: float, tol: float) -> bool:
    if math.isnan(a) or math.isnan(b):
        return math.isnan(a) and math.isnan(b)
    return abs(a - b) <= tol * max(1.0, abs(b)) if tol < 1e-6 else abs(a - b) <= tol


def _by_cell(items: Sequence[Mapping[str, str]], key: str) -> dict[tuple[str, str], Mapping[str, str]]:
    return {(r["cell_id"], r[key]): r for r in items}


# ---------------------------------------------------------------- topology from the tables

class Grid:
    """The network of the build tables with the switch state of one reference cell."""

    def __init__(self, texts: Mapping[str, str], state: Mapping[str, str], branches: Mapping[str, Mapping[str, str]]) -> None:
        self.buses = {r["bus_id"]: float(r["vn_kv"]) for r in rows(texts, "build/bus.csv")}
        self.switches = {r["switch_id"]: r for r in rows(texts, "build/switch.csv")}
        parent = {b: b for b in self.buses}

        def find(x: str) -> str:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def join(a: str, b: str) -> None:
            parent[find(a)] = find(b)

        closed = {sid: state[sid] == "1" for sid in self.switches}
        for sid, s in self.switches.items():
            if s["kind"] == "bus_bus" and closed[sid]:
                join(s["bus"], s["other_bus"])
        ends = {r["line_id"]: (r["from_bus"], r["to_bus"]) for r in rows(texts, "build/line.csv")}
        ends |= {r["tr_id"]: (r["hv_bus"], r["lv_bus"]) for r in rows(texts, "build/transformer.csv")}
        own = {}
        for sid, s in self.switches.items():
            if s["element"] in ends:
                own.setdefault(s["element"], []).append(sid)
        self.connecting = set()
        for br, (a, b) in ends.items():
            if branches[br]["in_service"] == "1" and all(closed[s] for s in own.get(br, ())):
                join(a, b)
                self.connecting.add(br)
        self.ends = ends
        self.island = {b: find(b) for b in self.buses}
        self.closed = closed


def _attached(texts: Mapping[str, str]) -> dict[str, tuple[str, str]]:
    """Element ID -> (kind, bus) for everything with one terminal."""
    out = {}
    for path, key, kind in (("build/static_generator.csv", "sgen_id", None), ("build/synchronous_machine.csv", "gen_id", "generator"),
                            ("build/external_grid.csv", "grid_id", "grid"), ("build/load.csv", "load_id", "load"),
                            ("build/motor.csv", "motor_id", "motor"), ("build/shunt.csv", "cap_id", "capacitor"),
                            ("build/earthing_transformer.csv", "zig_id", "earthing_transformer")):
        for r in rows(texts, path):
            out[r[key]] = (kind or r["kind"], r["bus"])
    return out


# ---------------------------------------------------------------- 1. re-solve

def check_resolve(texts: Mapping[str, str], inp, kernel=None) -> Check:
    from ..kernel import Kernel
    from . import reference
    from .handover import MARGIN_CRITERIA, stored_matrix

    c = Check("resolve", "重解核对：参考格子重解后与正式成果、参考结果一致")
    matrix = stored_matrix(inp)
    adopted = rows(texts, "reference/adopted_margins.csv")
    for r in adopted:
        k = reference.CellKey.parse(r["cell_id"])
        if r["recomputed_text"] != r["stored_text"] or r["stored_text"] != matrix[k.scenario][k.mode]:
            c.findings.append(f"{r['cell_id']}: 重算 {r['recomputed_text']}，正式矩阵 {matrix[k.scenario][k.mode]}，交接包 {r['stored_text']}")
    cells = rows(texts, "reference/cells.csv")
    kernel = kernel or Kernel.from_cases(inp.cases)
    found = reference.short_circuit(inp, kernel)
    solved = reference.solve_cells(inp, [reference.CellKey.parse(r["cell_id"]) for r in cells], kernel=kernel, found=found)
    buses, branches = _by_cell(rows(texts, "reference/bus.csv"), "bus_id"), _by_cell(rows(texts, "reference/branch.csv"), "branch_id")
    sources = _by_cell(rows(texts, "reference/source.csv"), "source_id")
    from .. import e2
    worst = {"vm_pu": 0.0, "flow": 0.0, "margin": 0.0}
    for r, s in zip(cells, solved):
        k = s.key
        text = e2.cell_text(s.cell)
        if text != r["stored_text"] or text != matrix[k.scenario][k.mode]:
            c.findings.append(f"{k.id}: 重解 {text}，存档 {r['stored_text']}")
        verdicts = {v.criterion: v for v in s.cell.verdicts if v.evaluated}
        for crit in MARGIN_CRITERIA:
            stored = num(r[f"margin_{crit}"])
            new = verdicts[crit].margin if crit in verdicts and verdicts[crit].margin is not None else math.nan
            if not _close(new, stored, TOL["margin"]):
                c.findings.append(f"{k.id}: {crit} 裕度 {new} ≠ {stored}")
            elif not math.isnan(new):
                worst["margin"] = max(worst["margin"], abs(new - stored))
        for bus, b in s.snapshot["buses"].items():
            ref = buses[(k.id, bus)]
            if not _close(b["vm_pu"], num(ref["vm_pu"]), TOL["vm_pu"]) or not _close(b["va_degree"], num(ref["va_degree"]), TOL["va_degree"]):
                c.findings.append(f"{k.id} {bus}: 电压 {b['vm_pu']}∠{b['va_degree']} ≠ {ref['vm_pu']}∠{ref['va_degree']}")
            elif not math.isnan(b["vm_pu"]):
                worst["vm_pu"] = max(worst["vm_pu"], abs(b["vm_pu"] - num(ref["vm_pu"])))
        for br, b in s.snapshot["branches"].items():
            ref = branches[(k.id, br)]
            for col in ("p_from_mw", "q_from_mvar", "p_to_mw", "q_to_mvar"):
                if not _close(b[col], num(ref[col]), TOL["flow"]):
                    c.findings.append(f"{k.id} {br}: {col} {b[col]} ≠ {ref[col]}")
                elif not math.isnan(b[col]):
                    worst["flow"] = max(worst["flow"], abs(b[col] - num(ref[col])))
        for src, v in s.snapshot["sources"].items():
            ref = sources[(k.id, src)]
            if v["role"] != ref["engine_role"] or not _close(v["p_mw"], num(ref["p_mw"]), TOL["flow"]) or not _close(v["q_mvar"], num(ref["q_mvar"]), TOL["flow"]):
                c.findings.append(f"{k.id} {src}: {v} ≠ {dict(ref)}")
    # short circuit: the scan of E3 against the stored per-bus values
    for r in rows(texts, "reference/sc_max.csv"):
        if r["allowed"] != "1":
            continue
        hi = found[(r["mode_id"], r["event_id"])]
        for col, got in (("ik_max_ka", hi.ik_ka.get(r["bus_id"])), ("ip_max_ka", hi.ip_ka.get(r["bus_id"]))):
            if not _close(math.nan if got is None else got, num(r[col]), TOL["ka"]):
                c.findings.append(f"Ik max {r['mode_id']} {r['event_id']} {r['bus_id']}: {col} {got} ≠ {r[col]}")
    c.stats = {"adopted_cells": len(adopted), "reference_cells": len(cells), "max_abs_dev": worst}
    return c


# ---------------------------------------------------------------- 2. read-back

def readback_net(texts: Mapping[str, str], cell_id: str):
    """A pandapower network from the package alone, with the fixed injections of one reference cell."""
    import pandapower as pp

    state = next(r for r in rows(texts, "reference/state.csv") if r["cell_id"] == cell_id)
    branch_ref = {r["branch_id"]: r for r in rows(texts, "reference/branch.csv") if r["cell_id"] == cell_id}
    bus_ref = {r["bus_id"]: r for r in rows(texts, "reference/bus.csv") if r["cell_id"] == cell_id}
    net = pp.create_empty_network(sn_mva=100.0, f_hz=50.0)
    idx = {}
    for r in rows(texts, "build/bus.csv"):
        idx[r["bus_id"]] = pp.create_bus(net, vn_kv=float(r["vn_kv"]), name=r["bus_id"])
    switches = rows(texts, "build/switch.csv")
    for r in rows(texts, "build/line.csv"):
        i = pp.create_line_from_parameters(net, idx[r["from_bus"]], idx[r["to_bus"]], float(r["length_km"]), float(r["r_ohm_per_km"]),
                                           float(r["x_ohm_per_km"]), float(r["c_nf_per_km"]), float(r["rated_current_ka"]),
                                           parallel=int(r["parallel"]), name=r["line_id"], in_service=branch_ref[r["line_id"]]["in_service"] == "1")
        for s in switches:
            if s["element"] == r["line_id"]:
                pp.create_switch(net, idx[s["bus"]], i, et="l", closed=state[s["switch_id"]] == "1", name=s["switch_id"])
    for r in rows(texts, "build/transformer.csv"):
        oltc = r["oltc"] == "1"
        i = pp.create_transformer_from_parameters(
            net, idx[r["hv_bus"]], idx[r["lv_bus"]], float(r["sn_mva"]), float(r["vn_hv_kv"]), float(r["vn_lv_kv"]), float(r["ukr_percent"]),
            float(r["uk_percent"]), float(r["pfe_kw"]), float(r["i0_percent"]), shift_degree=float(r["phase_shift_degree"]),
            tap_side=r["tap_side"].lower() if oltc else None, tap_neutral=int(r["tap_neutral"]) if oltc else None,
            tap_min=int(r["tap_min"]) if oltc else None, tap_max=int(r["tap_max"]) if oltc else None,
            tap_step_percent=float(r["tap_step_percent"]) if oltc else None, tap_pos=int(state[f"{r['tr_id']}_tap"]) if oltc else None,
            tap_changer_type="Ratio" if oltc else None, name=r["tr_id"], in_service=branch_ref[r["tr_id"]]["in_service"] == "1")
        for s in switches:
            if s["element"] == r["tr_id"]:
                pp.create_switch(net, idx[s["bus"]], i, et="t", closed=state[s["switch_id"]] == "1", name=s["switch_id"])
    for s in switches:
        if s["kind"] == "bus_bus":
            pp.create_switch(net, idx[s["bus"]], idx[s["other_bus"]], et="b", closed=state[s["switch_id"]] == "1", name=s["switch_id"])
    where = _attached(texts)
    for r in rows(texts, "reference/source.csv"):
        if r["cell_id"] != cell_id or r["pf_role"] == "off":
            continue
        bus = where[r["source_id"]][1]
        if r["pf_role"] == "slack":
            pp.create_ext_grid(net, idx[bus], vm_pu=float(bus_ref[bus]["vm_pu"]), va_degree=float(bus_ref[bus]["va_degree"]), name=r["source_id"])
        else:
            pp.create_sgen(net, idx[bus], p_mw=float(r["p_mw"]), q_mvar=float(r["q_mvar"]), name=r["source_id"])
    for r in rows(texts, "reference/load.csv"):
        if r["cell_id"] == cell_id and r["in_service"] == "1":
            pp.create_load(net, idx[where[r["load_id"]][1]], p_mw=float(r["p_mw"]), q_mvar=float(r["q_mvar"]), name=r["load_id"])
    for r in rows(texts, "reference/shunt.csv"):
        if r["cell_id"] == cell_id and r["in_service"] == "1":
            pp.create_sgen(net, idx[where[r["cap_id"]][1]], p_mw=0.0, q_mvar=float(r["q_inj_mvar"]), name=r["cap_id"])
    return net, idx


def check_readback(texts: Mapping[str, str]) -> Check:
    import pandapower as pp

    c = Check("readback", "回读核对：只用交接包建网、固定注入求解，与参考结果比较")
    worst = {"vm_pu": 0.0, "va_degree": 0.0, "flow": 0.0}
    cells = [r["cell_id"] for r in rows(texts, "reference/cells.csv")]
    bus_ref = _by_cell(rows(texts, "reference/bus.csv"), "bus_id")
    br_ref = _by_cell(rows(texts, "reference/branch.csv"), "branch_id")
    for cid in cells:
        net, idx = readback_net(texts, cid)
        try:
            pp.runpp(net, init="dc", calculate_voltage_angles=True, tolerance_mva=1e-10, max_iteration=50)  # as solve.power_flow.init
        except Exception as exc:  # noqa: BLE001 - any failure is a finding
            c.findings.append(f"{cid}: 回读潮流不收敛（{type(exc).__name__}）")
            continue
        for bus, i in idx.items():
            ref = bus_ref[(cid, bus)]
            vm, va = float(net.res_bus.vm_pu.at[i]), float(net.res_bus.va_degree.at[i])
            if ref["energized"] != "1":
                if not math.isnan(vm):
                    c.findings.append(f"{cid} {bus}: 参考不带电，回读 {vm:.6f} p.u.")
                continue
            dv, da = abs(vm - float(ref["vm_pu"])), abs(va - float(ref["va_degree"]))
            worst["vm_pu"], worst["va_degree"] = max(worst["vm_pu"], dv), max(worst["va_degree"], da)
            if dv > TOL["vm_pu"] or da > TOL["va_degree"]:
                c.findings.append(f"{cid} {bus}: 回读 {vm:.7f}∠{va:.4f}，参考 {ref['vm_pu']}∠{ref['va_degree']}")
        for table, key, a, b in (("line", "name", "from", "to"), ("trafo", "name", "hv", "lv")):
            res = getattr(net, f"res_{table}")
            for i, name in getattr(net, table)[key].items():
                ref = br_ref[(cid, name)]
                for col, rcol in ((f"p_{a}_mw", "p_from_mw"), (f"q_{a}_mvar", "q_from_mvar"), (f"p_{b}_mw", "p_to_mw"), (f"q_{b}_mvar", "q_to_mvar")):
                    got, want = float(res[col].at[i]), num(ref[rcol])
                    if math.isnan(want):
                        if not (math.isnan(got) or abs(got) < TOL["flow"]):
                            c.findings.append(f"{cid} {name}: 参考不带电流，回读 {col} {got}")
                        continue
                    worst["flow"] = max(worst["flow"], abs(got - want))
                    if abs(got - want) > TOL["flow"]:
                        c.findings.append(f"{cid} {name}: 回读 {col} {got:.6f}，参考 {want:.6f}")
    c.stats = {"cells": len(cells), "max_abs_dev": worst, "solver": f"pandapower {pp.__version__}"}
    return c


# ---------------------------------------------------------------- 3. physics

def _islands_of(texts: Mapping[str, str], cid: str) -> tuple[Grid, dict[str, Mapping[str, str]]]:
    state = next(r for r in rows(texts, "reference/state.csv") if r["cell_id"] == cid)
    branches = {r["branch_id"]: r for r in rows(texts, "reference/branch.csv") if r["cell_id"] == cid}
    return Grid(texts, state, branches), branches


def check_physics(texts: Mapping[str, str]) -> Check:
    c = Check("physics", "物理核对：岛内功率平衡、档位在范围内、电源不超额定、平衡源与正式成果一致")
    where = _attached(texts)
    limits = {r["config_key"].rsplit(".", 1)[-1]: float(r["upper"]) for r in rows(texts, "limits.csv") if r["criterion"] == "source_capacity"}
    sn = {r["sgen_id"]: float(r["sn_mva"]) for r in rows(texts, "build/static_generator.csv")} | \
         {r["gen_id"]: float(r["sn_mva"]) for r in rows(texts, "build/synchronous_machine.csv")}
    trafo = {r["tr_id"]: r for r in rows(texts, "build/transformer.csv")}
    bus_ref = _by_cell(rows(texts, "reference/bus.csv"), "bus_id")
    worst_balance = 0.0
    for cell in rows(texts, "reference/cells.csv"):
        cid = cell["cell_id"]
        grid, branches = _islands_of(texts, cid)
        balance: dict[str, float] = {}
        slack: dict[str, list[str]] = {}
        members: dict[str, dict[str, list[str]]] = {}
        for r in rows(texts, "reference/source.csv"):
            if r["cell_id"] != cid:
                continue
            kind, bus = where[r["source_id"]]
            isl = grid.island[bus]
            if r["pf_role"] != "off":
                balance[isl] = balance.get(isl, 0.0) + float(r["p_mw"])
                members.setdefault(isl, {}).setdefault(kind, []).append(r["source_id"])
            if r["pf_role"] == "slack":
                slack.setdefault(isl, []).append(r["source_id"])
            s = math.hypot(float(r["p_mw"]), float(r["q_mvar"]))
            if kind in limits and r["pf_role"] != "off" and s > sn[r["source_id"]] * limits[kind] / 100.0 + TOL["rating"]:
                c.findings.append(f"{cid} {r['source_id']}: {s:.3f} MVA 超过 {limits[kind]:g}% × {sn[r['source_id']]:g} MVA")
        for r in rows(texts, "reference/load.csv"):
            if r["cell_id"] == cid and r["in_service"] == "1":
                isl = grid.island[where[r["load_id"]][1]]
                balance[isl] = balance.get(isl, 0.0) - float(r["p_mw"])
        for br, r in branches.items():
            if r["carries"] == "1":
                a, b = grid.ends[br]
                isl = grid.island[a] if bus_ref[(cid, a)]["energized"] == "1" else grid.island[b]
                balance[isl] = balance.get(isl, 0.0) - float(r["loss_mw"])
        for isl, residual in balance.items():
            worst_balance = max(worst_balance, abs(residual))
            if abs(residual) > TOL["balance_mw"]:
                c.findings.append(f"{cid}: 电气岛 {isl} 有功不平衡 {residual:+.6f} MW")
        refs = set(cell["references"].split(";")) - {"-"}
        found = {s for v in slack.values() for s in v}
        if found != refs:
            c.findings.append(f"{cid}: 平衡源 {sorted(found)}，正式成果 {sorted(refs)}")
        if found - {r["source_id"] for r in rows(texts, "reference/source.csv") if r["cell_id"] == cid and r["is_reference"] == "1"}:
            c.findings.append(f"{cid}: pf_role 与 is_reference 不一致")
        for isl, ids in slack.items():
            if len(ids) != 1:
                c.findings.append(f"{cid}: 电气岛 {isl} 有 {len(ids)} 个平衡源 {ids}")
            have = members.get(isl, {})
            expected = sorted(have.get("grid", [])) or sorted(have.get("bess", [])) or sorted(have.get("generator", []))
            if expected and ids[0] != expected[0]:
                c.findings.append(f"{cid}: 电气岛 {isl} 平衡源 {ids[0]}，按“外网 > 储能 > 柴发、编号小者”应为 {expected[0]}")
        state = next(r for r in rows(texts, "reference/state.csv") if r["cell_id"] == cid)
        for tid, t in trafo.items():
            pos = int(state[f"{tid}_tap"])
            lo, hi = (int(t["tap_min"]), int(t["tap_max"])) if t["oltc"] == "1" else (0, 0)
            if not lo <= pos <= hi:
                c.findings.append(f"{cid} {tid}: 档位 {pos} 不在 [{lo}, {hi}]")
    c.stats = {"max_abs_island_residual_mw": worst_balance}
    return c


# ---------------------------------------------------------------- 4. rules

def expected_switches(texts: Mapping[str, str], mode_id: str, event_id: str, dispatch: Mapping[str, float]) -> tuple[dict[str, bool], bool]:
    """The switch state the modes table and the post-action table give, generator breakers by the dispatch."""
    mode = next(r for r in rows(texts, "modes.csv") if r["mode_id"] == mode_id)
    switches = {r["switch_id"]: mode[r["switch_id"]] == "1" for r in rows(texts, "build/switch.csv")}
    allowed = True
    started = set()
    for r in rows(texts, "post_actions.csv"):
        if r["mode_id"] != mode_id or r["event_id"] != event_id:
            continue
        allowed = r["allowed"] == "1"
        if r["action"] in ("open", "close"):
            switches[r["switch"]] = r["action"] == "close"
            if r["reason"] == "GENERATOR_START":
                started.add(r["switch"])
    for g in rows(texts, "build/synchronous_machine.csv"):
        dead = any(r["mode_id"] == mode_id and r["event_id"] == event_id and r["switch"] == g["switch"] and r["reason"] == "BUS_FAULT_TRIP"
                   for r in rows(texts, "post_actions.csv"))
        switches[g["switch"]] = not dead and (dispatch.get(g["gen_id"], 0.0) != 0.0 or g["switch"] in started)
    return switches, allowed


def check_rules(texts: Mapping[str, str]) -> Check:
    c = Check("rules", "规则核对：开关与方式表一致、无闭锁、接地规则、事后动作符合框架、格子在现行判据下通过")
    sections = {r["section_id"]: r for r in rows(texts, "sections.csv")}
    switch = {r["switch_id"]: r for r in rows(texts, "build/switch.csv")}
    events = {r["event_id"]: r for r in rows(texts, "contingencies.csv")}
    modes = {r["mode_id"]: r for r in rows(texts, "modes.csv")}
    zig = {r["switch"]: r["zig_id"] for r in rows(texts, "build/earthing_transformer.csv")}
    bus_kv = {r["bus_id"]: float(r["vn_kv"]) for r in rows(texts, "build/bus.csv")}
    for cell in rows(texts, "reference/cells.csv"):
        cid, mode_id, event_id = cell["cell_id"], cell["mode"], cell["event"]
        if cell["verdict"] != "P":
            c.findings.append(f"{cid}: 格子判定为 {cell['verdict']}（{cell['binding']}）")
        dispatch = {k[:-5]: float(v) for k, v in sections[cell["section"]].items() if k.endswith("_p_mw")}
        expected, allowed = expected_switches(texts, mode_id, event_id, dispatch)
        if not allowed:
            c.findings.append(f"{cid}: 事后动作表记该方式在该事故后闭锁")
        if cell["passed_interlock"] != "1":
            c.findings.append(f"{cid}: 闭锁判据未通过")
        state = next(r for r in rows(texts, "reference/state.csv") if r["cell_id"] == cid)
        diff = [sid for sid in expected if (state[sid] == "1") != expected[sid]]
        if diff:
            c.findings.append(f"{cid}: 开关 {diff} 与方式表 + 事后动作表不一致")
        grid, _ = _islands_of(texts, cid)
        energized = {grid.island[b] for b in bus_kv if next(r for r in rows(texts, "reference/bus.csv") if r["cell_id"] == cid and r["bus_id"] == b)["energized"] == "1"}
        closed_zig = [z for sw, z in zig.items() if state[sw] == "1"]
        if modes[mode_id]["pcc"] != "ISLAND":
            if closed_zig:
                c.findings.append(f"{cid}: 并网时接地变 {closed_zig} 投入")
        else:
            for isl in energized:
                at35 = [b for b, kv in bus_kv.items() if grid.island[b] == isl and kv == 35.0 and not b.startswith("BUS_GRID")]
                if not at35:
                    continue
                here = [z for sw, z in zig.items() if state[sw] == "1" and grid.island[switch[sw]["bus"]] == isl]
                if len(here) != 1:
                    c.findings.append(f"{cid}: 离网电气岛 {isl} 投入接地变 {here}，应为一台")
    # the actions themselves, for every event and mode of the package
    for r in rows(texts, "post_actions.csv"):
        ev, reason, sid = events[r["event_id"]], r["reason"], r["switch"]
        if reason == "OTHER":
            c.findings.append(f"{r['event_id']} {r['mode_id']}: 未归类的动作 {sid} {r['action']}")
        elif reason == "BUS_FAULT_TRIP" and ev["dead_bus"] not in (switch[sid]["bus"], switch[sid]["other_bus"]):
            c.findings.append(f"{r['event_id']} {r['mode_id']}: {sid} 不在故障母线 {ev['dead_bus']} 上")
        elif reason == "STATION_SEPARATION" and switch[sid]["role"] != "main_transformer_side":
            c.findings.append(f"{r['event_id']} {r['mode_id']}: 分站动作 {sid} 不是主变两侧断路器")
        elif reason == "STATION_SEPARATION" and modes[r["mode_id"]]["pcc"] != "ISLAND" and r["allowed"] == "1" and "BUS_LOAD_35" not in ev["dead_bus"]:
            c.findings.append(f"{r['event_id']} {r['mode_id']}: 并网方式下出现分站动作")
        elif reason == "EARTHING_INTERLOCK" and sid not in zig:
            c.findings.append(f"{r['event_id']} {r['mode_id']}: 接地变联锁动作 {sid} 不是接地变断路器")
        elif reason == "GENERATOR_START" and switch[sid]["role"] != "generator":
            c.findings.append(f"{r['event_id']} {r['mode_id']}: 起动动作 {sid} 不是柴发断路器")
    formal = [e for e, r in events.items() if r["set"] == "formal"]
    c.stats = {"reference_cells": len(rows(texts, "reference/cells.csv")), "post_action_rows": len(rows(texts, "post_actions.csv")),
               "formal_events": len(formal), "supplementary_events": len(events) - len(formal)}
    return c


# ---------------------------------------------------------------- 5. consistency

ID_COLUMN = {"build/bus.csv": "bus_id", "build/line.csv": "line_id", "build/transformer.csv": "tr_id", "build/static_generator.csv": "sgen_id",
             "build/synchronous_machine.csv": "gen_id", "build/external_grid.csv": "grid_id", "build/load.csv": "load_id",
             "build/motor.csv": "motor_id", "build/shunt.csv": "cap_id", "build/earthing_transformer.csv": "zig_id", "build/switch.csv": "switch_id"}


def check_consistency(texts: Mapping[str, str]) -> Check:
    c = Check("consistency", "一致性核对：引用的元件都在建网表、编号唯一、无空白、逐时步数单位符号与清单一致")
    manifest = json.loads(texts["manifest.json"])
    listed = manifest["files"]
    present = {p for p in texts if p != "manifest.json"}
    if set(listed) != present:
        c.findings.append(f"清单与文件不符：多 {sorted(present - set(listed))}，缺 {sorted(set(listed) - present)}")
    for path, meta in listed.items():
        if path not in texts:
            continue
        if hashlib.sha256(texts[path].encode("utf-8")).hexdigest() != meta["sha256"]:
            c.findings.append(f"{path}: SHA-256 与清单不符")
        table = rows(texts, path)
        header = next(csv.reader(io.StringIO(texts[path])))
        if header != meta["columns"]:
            c.findings.append(f"{path}: 列与清单不符")
        if len(table) != meta["rows"]:
            c.findings.append(f"{path}: {len(table)} 行，清单 {meta['rows']} 行")
        nullable = set(meta["nullable"])
        for i, r in enumerate(table, start=2):
            for col, v in r.items():
                if v == "" or v is None:
                    c.findings.append(f"{path}:{i} {col} 空白")
                elif v == "NA" and col not in nullable:
                    c.findings.append(f"{path}:{i} {col} 为 NA，该列不允许")
        for col, unit in meta["units"].items():
            if manifest["units"].get("_" + col.rsplit("_", 1)[-1]) is None and unit not in manifest["units"].values():
                c.findings.append(f"{path}: {col} 的单位 {unit} 不在清单单位表")
    ids: dict[str, str] = {}
    for path, col in ID_COLUMN.items():
        for r in rows(texts, path):
            if r[col] in ids:
                c.findings.append(f"编号重复：{r[col]}（{ids[r[col]]}、{path}）")
            ids[r[col]] = path
            if r["pf_name"] != r[col]:
                c.findings.append(f"{path}: {r[col]} 的 PowerFactory 名称为 {r['pf_name']}")
    buses = {i for i, p in ids.items() if p == "build/bus.csv"}
    switches = {i for i, p in ids.items() if p == "build/switch.csv"}
    branches = {i for i, p in ids.items() if p in ("build/line.csv", "build/transformer.csv")}

    def need(where: str, value: str, pool: set[str]) -> None:
        if value not in ("NA", "-") and value not in pool:
            c.findings.append(f"{where}: 引用了不存在的 {value}")

    for path, cols in (("build/line.csv", ("from_bus", "to_bus")), ("build/transformer.csv", ("hv_bus", "lv_bus")),
                       ("build/static_generator.csv", ("bus",)), ("build/synchronous_machine.csv", ("bus",)), ("build/external_grid.csv", ("bus", "pcc_bus")),
                       ("build/load.csv", ("bus",)), ("build/motor.csv", ("bus",)), ("build/shunt.csv", ("bus",)),
                       ("build/earthing_transformer.csv", ("bus",)), ("build/switch.csv", ("bus", "other_bus"))):
        for r in rows(texts, path):
            for col in cols:
                need(f"{path} {col}", r[col], buses)
    for path, col in (("build/static_generator.csv", "switch"), ("build/synchronous_machine.csv", "switch"), ("build/load.csv", "switch"),
                      ("build/motor.csv", "switch"), ("build/shunt.csv", "switch"), ("build/earthing_transformer.csv", "switch"),
                      ("build/external_grid.csv", "pcc_switch")):
        for r in rows(texts, path):
            need(f"{path} {col}", r[col], switches)
    for r in rows(texts, "build/switch.csv"):
        need(f"build/switch.csv element {r['switch_id']}", r["element"], set(ids))
    mode_rows = rows(texts, "modes.csv")
    for sid in switches:
        if any(sid not in r for r in mode_rows):
            c.findings.append(f"modes.csv 缺开关 {sid}")
    for r in rows(texts, "contingencies.csv"):
        for e in r["elements"].split():
            need(f"contingencies.csv {r['event_id']}", e, buses if r["kind"] == "bus" else branches)
        need(f"contingencies.csv {r['event_id']} dead_bus", r["dead_bus"], buses)
        for s in r["breakers_tripped_at_fault"].split():
            need(f"contingencies.csv {r['event_id']}", s, switches)
    event_ids = {r["event_id"] for r in rows(texts, "contingencies.csv")}
    mode_ids = {r["mode_id"] for r in mode_rows}
    for r in rows(texts, "post_actions.csv"):
        need("post_actions.csv event", r["event_id"], event_ids)
        need("post_actions.csv mode", r["mode_id"], mode_ids)
        for s in r["switch"].split():
            need(f"post_actions.csv {r['event_id']} {r['mode_id']}", s, switches | branches)
    for path in ("sections.csv", "motor_start_states.csv", "hourly/element_p_y0001.csv"):
        header = next(csv.reader(io.StringIO(texts[path])))
        for col in header:
            if col.endswith("_p_mw"):
                need(f"{path} column", col[:-5], set(ids))
    for path, col, pool in (("reference/bus.csv", "bus_id", buses), ("reference/branch.csv", "branch_id", branches),
                            ("reference/source.csv", "source_id", set(ids)), ("reference/load.csv", "load_id", set(ids)),
                            ("reference/shunt.csv", "cap_id", set(ids)), ("reference/sc_max.csv", "bus_id", buses),
                            ("reference/sc_min.csv", "bus_id", buses)):
        for r in rows(texts, path):
            need(f"{path}", r[col], pool)
    for r in rows(texts, "reference/cells.csv"):
        need("reference/cells.csv mode", r["mode"], mode_ids)
        need("reference/cells.csv event", r["event"], event_ids)
    gens = {i for i, p in ids.items() if p == "build/synchronous_machine.csv"}
    choices = rows(texts, "sc_generator_choices.csv")
    for r in choices:
        need("sc_generator_choices.csv mode", r["mode_id"], mode_ids)
        need("sc_generator_choices.csv event", r["event_id"], event_ids | {"NONE"})
        if r["generators_in_service"] != "-":
            for g in r["generators_in_service"].split():
                need(f"sc_generator_choices.csv {r['mode_id']} {r['event_id']}", g, gens)
    groups: dict[tuple, list] = {}
    for r in choices:
        groups.setdefault((r["mode_id"], r["event_id"], r["case"]), []).append(r)
    sc_max = rows(texts, "reference/sc_max.csv")
    for m in {r["mode_id"] for r in sc_max}:
        for e in {r["event_id"] for r in sc_max}:
            for case in ("max", "min"):
                if (m, e, case) not in groups:
                    c.findings.append(f"sc_generator_choices.csv 缺 {m} {e} {case}")
    for key, g in groups.items():
        allowed = {r["allowed"] for r in g}
        if allowed == {"0"}:
            if len(g) != 1 or g[0]["choice"] != "0" or g[0]["generators_in_service"] != "-":
                c.findings.append(f"sc_generator_choices.csv {key} 联锁不允许，却列了发电机组合")
        elif allowed == {"1"}:
            if sorted(int(r["choice"]) for r in g) != list(range(1, len(g) + 1)):
                c.findings.append(f"sc_generator_choices.csv {key} 组合编号不连续")
        else:
            c.findings.append(f"sc_generator_choices.csv {key} allowed 不一致")
    # hourly: 8760 consecutive one-hour steps, units and signs of the manifest
    hourly = rows(texts, "hourly/element_p_y0001.csv")
    if len(hourly) != 8760:
        c.findings.append(f"逐时曲线 {len(hourly)} 步，应为 8760")
    times = [datetime.strptime(r["timestamp"], "%Y-%m-%d %H:%M") for r in hourly]
    for i, r in enumerate(hourly):
        if int(r["hour"]) != i:
            c.findings.append(f"逐时曲线第 {i} 步的 hour 为 {r['hour']}")
            break
        if i and times[i] - times[i - 1] != timedelta(hours=1):
            c.findings.append(f"逐时曲线第 {i} 步与上一步相隔 {times[i] - times[i - 1]}")
            break
        if r["mode_id"] not in mode_ids:
            c.findings.append(f"逐时曲线第 {i} 步的方式 {r['mode_id']} 不在方式表")
            break
    units = listed["hourly/element_p_y0001.csv"]["units"]
    for col in units:
        if col.endswith("_p_mw") and units[col] != "MW":
            c.findings.append(f"逐时曲线 {col} 单位 {units[col]}")
    kind = {i: p for i, p in ids.items()}
    load_like = {i for i, p in kind.items() if p in ("build/load.csv", "build/motor.csv")}
    gen_like = {i for i, p in kind.items() if p == "build/synchronous_machine.csv"} | \
               {r["sgen_id"] for r in rows(texts, "build/static_generator.csv") if r["kind"] == "pv"}
    for path, table in (("sections.csv", rows(texts, "sections.csv")), ("motor_start_states.csv", rows(texts, "motor_start_states.csv")),
                        ("hourly/element_p_y0001.csv", hourly)):
        bad = set()
        for r in table:
            for col, v in r.items():
                if not col.endswith("_p_mw"):
                    continue
                e, p = col[:-5], float(v)
                if (e in load_like and p > 1e-12) or (e in gen_like and p < -1e-12):
                    bad.add(e)
        if bad:
            c.findings.append(f"{path}: {sorted(bad)} 的符号与“发出为正”不符")
    c.stats = {"files": len(listed), "ids": len(ids), "hourly_steps": len(hourly)}
    return c


# ---------------------------------------------------------------- all

def run(texts: Mapping[str, str], inp=None, *, resolve: bool = True, readback: bool = True) -> list[Check]:
    checks: list[Callable[[], Check]] = []
    if resolve:
        if inp is None:
            raise ValueError("the re-solve check needs the inputs")
        checks.append(lambda: check_resolve(texts, inp))
    if readback:
        checks.append(lambda: check_readback(texts))
    checks += [lambda: check_physics(texts), lambda: check_rules(texts), lambda: check_consistency(texts)]
    return [f() for f in checks]


def report(checks: Sequence[Check], manifest_sha: str) -> tuple[str, str]:
    """The report as Markdown and JSON."""
    lines = ["# 交接包自检报告（第四部分）", "", f"交接包清单 manifest.json SHA-256：`{manifest_sha}`", "",
             "| # | 核对项 | 结果 | 发现 | 统计 |", "| --- | --- | --- | --- | --- |"]
    for i, ch in enumerate(checks, start=1):
        lines.append(f"| {i} | {ch.title} | {'通过' if ch.passed else '不通过'} | {len(ch.findings)} | `{json.dumps(ch.stats, ensure_ascii=False)}` |")
    for ch in checks:
        if ch.findings:
            lines += ["", f"## {ch.name} 的发现（前 50 条）", ""] + [f"- {f}" for f in ch.findings[:50]]
    lines += ["", "说明：本自检只在引擎和 pandapower 中运行，PowerFactory 侧未在 PowerFactory 中运行过。", ""]
    data = {"manifest_sha256": manifest_sha, "passed": all(ch.passed for ch in checks),
            "checks": [{"name": ch.name, "title": ch.title, "passed": ch.passed, "findings": ch.findings, "stats": ch.stats} for ch in checks]}
    return "\n".join(lines), json.dumps(data, ensure_ascii=False, indent=1) + "\n"
