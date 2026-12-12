# -*- coding: utf-8 -*-
"""Save T4 operation scenarios and verify every switch against modes.csv.

PowerFactory functions: Operation Scenarios (IntScenario).
Licence: Scripting and Automation.
"""

import json
from pathlib import Path

from pf_common import Stop, main


def require(test, message, *items):
    if not test:
        raise Stop(message, list(map(str, items)))


def persist(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def run(ctx, verify_only=False):
    app = ctx.app
    out = Path(ctx.exports)
    out.mkdir(parents=True, exist_ok=True)
    suffix = "verify" if verify_only else "create"
    report_path = out / ("pkg1_" + suffix + ".json")
    require(app.GetActiveScenario() is None, "需要基础算例，无活动场景")
    scenario_class = ctx.cls("scenario")
    folder = app.GetProjectFolder(ctx.iface.v("folders.scenarios"))
    grid_pattern = "*." + ctx.iface.v("build.classes.network")
    grids = [g for g in app.GetProjectFolder(ctx.iface.v("build.folders.network")).GetContents(grid_pattern, 1)
             if g.loc_name == ctx.iface.v("project.name")]
    require(len(grids) == 1 and grids[0] in app.GetCalcRelevantObjects(grid_pattern), "活动电网身份不符", grids)
    switch_rows = ctx.read("build/switch.csv")
    modes = ctx.read("modes.csv")
    switches = [r["switch_id"] for r in switch_rows]
    require(len(set(switches)) == len(switches) and switches, "开关编号重复或为空")
    require(len(set(r["mode_id"] for r in modes)) == len(modes) and modes, "运行方式编号重复或为空")
    for mode in modes:
        require(set(k for k in mode if k.startswith("SW_")) == set(switches), "方式表与开关表不一致", mode["mode_id"])
        require(all(mode[s] in ("0", "1") for s in switches), "开关位不是 0/1", mode["mode_id"])
    objects = ctx.require({
        "switch_bus_bus": [r["switch_id"] for r in switch_rows if r["kind"] == "bus_bus"],
        "switch_cubicle": [r["switch_id"] for r in switch_rows if r["kind"] == "element"],
    }, grid=grids[0])
    require(set(objects) == set(switches), "存在不支持或缺失的开关类别")
    attr = ctx.attr("switch.closed")
    initial = {}
    catalog = {}
    for sid, obj in objects.items():
        cls = obj.GetClassName()
        require(obj.HasAttribute(attr) and app.IsScenarioAttribute(cls, attr) == 1, "开关状态不是场景属性", sid, cls, attr)
        catalog[sid] = dict(path=obj.GetFullName(), cls=cls, attr=attr, unit=obj.GetAttributeUnit(attr),
                            description=obj.GetAttributeDescription(attr))
        initial[sid] = obj.GetAttribute(attr)
    require(all(state in (0, 1) for state in initial.values()), "初始开关位无效")
    report = dict(workspace=app.GetWorkspaceDirectory(), project=app.GetActiveProject().GetFullName(),
                  study_case=app.GetActiveStudyCase().GetFullName(), grid=grids[0].GetFullName(),
                  study_time=app.GetStudyTimeObject().GetAttribute(ctx.attr("common.study_time")), verify_only=verify_only,
                  inventory=catalog, baseline=initial, modes=[])
    prefix = ctx.iface.v("project.scenario_prefix")
    readings = []
    try:
        for mode in modes:
            mid = mode["mode_id"]
            name = prefix + mid
            desired = {s: int(mode[s]) for s in switches}
            candidates = [s for s in folder.GetContents("*." + scenario_class, 1) if s.loc_name == name]
            require(len(candidates) <= 1 and (candidates or not verify_only), "运行方式缺失或重名", name)
            scenario = candidates[0] if candidates else folder.CreateObject(scenario_class, name)
            require(scenario is not None, "创建运行方式失败", name)
            record = dict(mode=mid, name=name, path=scenario.GetFullName(), existed=bool(candidates), switches=[])
            report["modes"].append(record)
            try:
                if app.GetActiveScenario() != scenario:
                    scenario.Activate()
                require(app.GetActiveScenario() == scenario, "运行方式不能激活", name)
                if not verify_only and not candidates:
                    for sid, obj in objects.items():
                        if obj.GetAttribute(attr) != desired[sid]:
                            require(obj.SetAttribute(attr, desired[sid]) in (None, 0), "开关写入失败", name, sid)
                        require(obj.GetAttribute(attr) == desired[sid], "开关即时回读不符", name, sid)
                    record["save_rc"] = scenario.Save()
                    require(record["save_rc"] in (None, 0, 1), "场景保存失败", name, record["save_rc"])
                    scenario.Deactivate(0)
                    require(app.GetActiveScenario() is None, "未恢复基础场景", name)
                    scenario.Activate()
                    require(app.GetActiveScenario() == scenario, "保存后激活失败", name)
                for sid, obj in objects.items():
                    actual = obj.GetAttribute(attr)
                    stored = scenario.GetOperationValue(obj, attr, 0)
                    record["switches"].append(dict(switch_id=sid, expected=desired[sid], actual=actual, stored=stored))
                    require(isinstance(stored, (list, tuple)) and len(stored) == 2 and stored[0] == 0
                            and stored[1] == desired[sid] and actual == desired[sid], "场景数据库与开关回读不符", name, sid, desired[sid], actual, stored)
                    readings.append(dict(mode_id=mid, scenario_name=name, switch_id=sid,
                                         expected_closed=desired[sid], actual_closed=actual))
            finally:
                if app.GetActiveScenario() == scenario:
                    scenario.Deactivate(0)
                record["baseline_restored"] = (app.GetActiveScenario() is None and all(
                    obj.GetAttribute(attr) == initial[sid] for sid, obj in objects.items()))
                require(record["baseline_restored"], "场景切出后基础开关位未恢复", name)
        require(len(readings) == len(modes) * len(switches), "运行方式回读行数不完整")
        stream, writer = ctx.writer("pkg1_scenarios.csv")
        with stream:
            writer.writerows(readings)
        report["complete"] = True
    finally:
        persist(report_path, report)


def body(ctx):
    run(ctx)


if __name__ == "__main__":
    raise SystemExit(main("pkg1", body))
