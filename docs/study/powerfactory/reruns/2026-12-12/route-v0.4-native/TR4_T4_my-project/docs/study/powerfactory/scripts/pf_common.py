# -*- coding: utf-8 -*-
"""Shared helpers of the TR4 T4 PowerFactory 2024 scripts (pkg0-pkg7).

各研究包的实际运行、前置检查和未测项目见 verification/study_status.json。
Individual interface names and their verification status are in pf_interface.json.

What the scripts do, and only that: put data in (from the handover
package), call PowerFactory's own commands, take results out (to CSV with
the columns of pf_interface.json "exports"). No algorithm of PowerFactory
is rewritten here.

Run inside PowerFactory (Python command object, the script's folder on the
path) or from an external Python with the PowerFactory module (engine
mode): ``python pkg0_model_check.py --interface pf_interface.json``.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))


class Stop(Exception):
    """Something the script needs is missing: the run stops and lists what."""

    def __init__(self, title, items):
        super().__init__(title)
        self.title = title
        self.items = list(items)


class Interface:
    def __init__(self, path):
        with open(path, encoding="utf-8") as f:
            self.data = json.load(f)
        paths = self.data.get("paths", {})
        if paths.get("_relative_to_interface") is True:
            base = Path(path).resolve().parent
            for key in ("handover", "exports", "workspace"):
                if paths.get(key):
                    paths[key] = str((base / paths[key]).resolve())

    def v(self, dotted):
        node = self.data
        for part in dotted.split("."):
            node = node[part]
        if isinstance(node, dict) and "value" in node:
            return node["value"]
        return node


class Context:
    """The application, the interface, the paths, and the objects found by ID."""

    def __init__(self, pkg, iface, app):
        self.pkg = pkg
        self.iface = iface
        self.app = app
        self.handover = iface.v("paths.handover")
        self.exports = iface.v("paths.exports")
        self._objects = {}

    # ---- names
    def cls(self, key):
        return self.iface.v("classes." + key)

    def attr(self, key):
        return self.iface.v("attributes." + key)

    def opt(self, key):
        return self.iface.v("options." + key)

    def cmd(self, key):
        """The study case's command of a class (created if the case has none)."""
        return self.app.GetFromStudyCase(self.iface.v("commands." + key))

    # ---- data
    def read(self, relative):
        with open(os.path.join(self.handover, relative), newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def writer(self, name):
        columns = self.iface.v("exports")[name]
        os.makedirs(self.exports, exist_ok=True)
        stream = open(os.path.join(self.exports, name), "w", newline="", encoding="utf-8")
        w = csv.DictWriter(stream, fieldnames=columns, lineterminator="\n")
        w.writeheader()
        return stream, w

    # ---- objects
    def find(self, cls_key, ids, grid=None):
        """Find each ID uniquely; a supplied grid also includes inactive elements."""
        cls = self.cls(cls_key)
        objects = (grid.GetContents("*." + cls, 1) if grid is not None
                   else self.app.GetCalcRelevantObjects("*." + cls))
        by_name = {}
        for obj in objects:
            by_name.setdefault(obj.loc_name, []).append(obj)
        found, missing = {}, []
        for i in ids:
            candidates = by_name.get(i, [])
            if len(candidates) == 1:
                found[i] = candidates[0]
            else:
                missing.append("%s.%s" % (i, cls))
        self._objects.update(found)
        return found, missing

    def require(self, wanted, grid=None):
        """wanted: {class key: [IDs]}. Stops with the full list if any is missing."""
        found, missing = {}, []
        for cls_key, ids in wanted.items():
            f, m = self.find(cls_key, ids, grid)
            found.update(f)
            missing += m
        if missing:
            path = os.path.join(self.exports, "%s_missing_objects.csv" % self.pkg)
            os.makedirs(self.exports, exist_ok=True)
            with open(path, "w", newline="", encoding="utf-8") as stream:
                w = csv.writer(stream, lineterminator="\n")
                w.writerow(["object"])
                for m in missing:
                    w.writerow([m])
            raise Stop("PowerFactory 工程中找不到以下对象（名称 = 元件编号），见 %s" % path, missing)
        return found

    def obj(self, element_id):
        return self._objects[element_id]

    # ---- attributes
    def get(self, obj, key):
        return obj.GetAttribute(self.attr(key))

    def set(self, obj, key, value):
        obj.SetAttribute(self.attr(key), value)

    def set_options(self, command, key):
        for name, value in self.opt(key).items():
            command.SetAttribute(name, value)


def parse(pkg):
    ap = argparse.ArgumentParser(description=f"TR4 T4 · PowerFactory 2024 · {pkg}")
    ap.add_argument("--interface", default=os.path.join(HERE, "pf_interface.json"))
    args, _ = ap.parse_known_args()
    return Interface(args.interface)


def licensed(iface, pkg):
    needs = iface.v("packages")[pkg]["needs"]
    have = iface.v("licence")
    return [n for n in needs if have.get(n) is not True]


def connect(iface):
    import importlib

    mode = iface.v("connect.mode")
    pf = importlib.import_module(iface.v("connect.module"))
    if mode == "inside":
        app = pf.GetApplication()
    elif mode == "engine":
        workspace = Path(iface.v("paths").get("workspace") or "")
        if not workspace.is_absolute() or not workspace.is_dir():
            raise Stop("Engine 需要现有独立工作库的绝对路径", ["paths.workspace", str(workspace)])
        workspace = workspace.resolve()
        app = pf.GetApplicationExt(None, None, f'/general.workspacedirectory "{workspace}"')
        if app is not None:
            actual = app.GetWorkspaceDirectory()
            if not actual or not Path(actual).is_absolute() or Path(actual).resolve() != workspace:
                raise Stop("PowerFactory 工作库回读不一致", [str(workspace), str(actual)])
    else:
        raise Stop("未知的 PowerFactory 连接方式", [mode])
    if app is None:
        raise Stop("拿不到 PowerFactory 应用对象", [mode])
    project = iface.v("project.name")
    if app.ActivateProject(project) != 0:
        raise Stop("工程不能激活", [project])
    active = app.GetActiveProject()
    if active is None or project not in (active.loc_name, active.GetFullName()):
        raise Stop("活动工程与配置不一致", [project])
    case_name = iface.v("project.study_case")
    cases = [c for c in app.GetProjectFolder(iface.v("folders.study_cases")).GetContents("*." + iface.v("folders.study_case_class"), 1) if c.loc_name == case_name]
    if len(cases) != 1:
        raise Stop("需要唯一匹配的算例", [case_name, str(len(cases))])
    if app.GetActiveStudyCase() != cases[0]:
        cases[0].Activate()
    if app.GetActiveStudyCase() != cases[0]:
        raise Stop("算例激活或回读失败", [case_name])
    return app


def main(pkg, body):
    """Licence gate, connection, the package body; a Stop prints its list and exits with 2."""
    iface = parse(pkg)
    missing = licensed(iface, pkg)
    exports = iface.v("paths.exports")
    if missing:
        os.makedirs(exports, exist_ok=True)
        with open(os.path.join(exports, "%s_SKIPPED.txt" % pkg), "w", encoding="utf-8") as f:
            f.write("%s 未运行：许可模块 %s 未在 pf_interface.json licence 中填为 true。\n" % (pkg, ", ".join(missing)))
        print("%s skipped: licence %s not confirmed" % (pkg, missing))
        return 0
    try:
        app = connect(iface)
        ctx = Context(pkg, iface, app)
        body(ctx)
    except Stop as stop:
        print("STOP: " + stop.title)
        for item in stop.items:
            print("  " + item)
        return 2
    print("%s done" % pkg)
    return 0


# ---------------------------------------------------------------- shared steps

def build_ids(ctx):
    """Every element of the build tables, by class key of pf_interface.json."""
    def ids(path, col):
        return [r[col] for r in ctx.read(path)]
    switches = ctx.read("build/switch.csv")
    return {
        "bus": ids("build/bus.csv", "bus_id"), "line": ids("build/line.csv", "line_id"), "transformer": ids("build/transformer.csv", "tr_id"),
        "static_generator": ids("build/static_generator.csv", "sgen_id"), "synchronous_machine": ids("build/synchronous_machine.csv", "gen_id"),
        "external_grid": ids("build/external_grid.csv", "grid_id"), "load": ids("build/load.csv", "load_id"), "motor": ids("build/motor.csv", "motor_id"),
        "shunt": ids("build/shunt.csv", "cap_id"), "earthing_transformer": ids("build/earthing_transformer.csv", "zig_id"),
        "switch_bus_bus": [s["switch_id"] for s in switches if s["kind"] == "bus_bus"],
        "switch_cubicle": [s["switch_id"] for s in switches if s["kind"] == "element"],
    }


def source_class(ctx, source_id):
    for key in ("static_generator", "synchronous_machine", "external_grid"):
        if source_id in [r for r in build_ids(ctx)[key]]:
            return key
    raise Stop("电源不在建网表", [source_id])


def set_switches(ctx, states):
    """states: {switch ID: True (closed) / False}."""
    for sid, closed in states.items():
        ctx.set(ctx.obj(sid), "switch.closed", 1 if closed else 0)


def set_taps(ctx, taps):
    for tid, pos in taps.items():
        ctx.set(ctx.obj(tid), "transformer.tap_pos", int(pos))


def set_capacitors(ctx, on):
    for cid, closed in on.items():
        ctx.set(ctx.obj(cid), "shunt.steps", 1 if closed else 0)


def set_out_of_service(ctx, element_ids, out=True):
    for e in element_ids:
        ctx.set(ctx.obj(e), "common.out_of_service", 1 if out else 0)


def state_of(row, switch_ids, tr_ids, cap_ids):
    return ({s: row[s] == "1" for s in switch_ids}, {t: int(row[t + "_tap"]) for t in tr_ids}, {c: row[c + "_in"] == "1" for c in cap_ids})


def run_load_flow(ctx, option_keys):
    ldf = ctx.cmd("load_flow")
    for key in option_keys:
        ctx.set_options(ldf, "load_flow." + key)
    return ldf.Execute() == 0


def scenario(ctx, mode_id):
    """The operation scenario of a mode (made by pkg1)."""
    name = ctx.iface.v("project.scenario_prefix") + mode_id
    folder = ctx.app.GetProjectFolder(ctx.iface.v("folders.scenarios"))
    found = [s for s in folder.GetContents("*." + ctx.cls("scenario"), 1) if s.loc_name == name]
    if not found:
        raise Stop("找不到运行方式（先运行 pkg1）", [name])
    return found[0]


def apply_dispatch(ctx, section_row, loads, motors):
    """Active power of the section (generation positive); loads at their rated Q/P ratio; motors by their P and rated cos phi."""
    for col, value in section_row.items():
        if not col.endswith("_p_mw"):
            continue
        e = col[:-5]
        p = float(value)
        if e in loads:
            ld = loads[e]
            ctx.set(ctx.obj(e), "load.p_mw", -p)
            ctx.set(ctx.obj(e), "load.q_mvar", -p * float(ld["q_rated_mvar"]) / float(ld["p_rated_mw"]))
        elif e in motors:
            ctx.set(ctx.obj(e), "motor.p_mw", -p)  # sign convention of the motor model: 待我核对 (attributes.motor.p_mw)
        elif e.startswith("GRID_"):
            continue  # the external grid balances
        else:
            ctx.set(ctx.obj(e), "source.p_set_mw", p)


def mode_switches(ctx, mode_id):
    """The switch positions of a mode (modes.csv)."""
    ids = build_ids(ctx)
    row = next(r for r in ctx.read("modes.csv") if r["mode_id"] == mode_id)
    return {s: row[s] == "1" for s in ids["switch_bus_bus"] + ids["switch_cubicle"]}


def event_actions(ctx, event_id, mode_id):
    """(outaged elements, {switch: closed} after the automatic actions, allowed) of post_actions.csv."""
    outaged, switches, allowed = [], {}, True
    for r in ctx.read("post_actions.csv"):
        if r["event_id"] != event_id or r["mode_id"] != mode_id:
            continue
        allowed = r["allowed"] == "1"
        if r["action"] == "out_of_service":
            outaged += r["switch"].split()
        elif r["action"] in ("open", "close"):
            switches[r["switch"]] = r["action"] == "close"
    return outaged, switches, allowed


def apply_event(ctx, event_id, mode_id, dispatch=None):
    """Put the network in the state after an event and its automatic actions; returns a function that undoes it.

    Generator breakers: closed if the section dispatches the generator, or if the
    action list starts it; opened if the event trips them.
    """
    base = mode_switches(ctx, mode_id)
    outaged, actions, allowed = event_actions(ctx, event_id, mode_id)
    gens = {r["gen_id"]: r["switch"] for r in ctx.read("build/synchronous_machine.csv")}
    state = dict(base)
    for g, sw in gens.items():
        state[sw] = bool(dispatch and float(dispatch.get(g + "_p_mw", 0.0)) != 0.0)
    state.update(actions)
    set_switches(ctx, state)
    set_out_of_service(ctx, outaged, True)

    def undo():
        set_out_of_service(ctx, outaged, False)
        set_switches(ctx, base)
    return undo, allowed


def result_values(ctx, res, objects, variable_key):
    """{(row, object ID): value} of a result object (ElmRes) for one variable; method names in attributes.result (待我核对)."""
    getattr(res, ctx.attr("result.load"))()
    n = getattr(res, ctx.attr("result.rows"))()
    out = {}
    for oid, o in objects.items():
        col = getattr(res, ctx.attr("result.find_column"))(o, ctx.attr(variable_key))
        if col < 0:
            continue
        for row in range(n):
            err, value = getattr(res, ctx.attr("result.get_value"))(row, col)
            if err == 0:
                out[(row, oid)] = value
    return out
