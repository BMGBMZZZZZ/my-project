# -*- coding: utf-8 -*-
"""包 1：运行方式（未在 PowerFactory 中运行过）。

One operation scenario per mode of modes.csv (the five modes of the cover),
named <scenario_prefix><mode_id>: every switch position of the mode,
earthing-transformer breakers included (after the interlock), main
transformer breakers on both sides, generator breakers open (they follow
the dispatch: pkg2-pkg4 close them as the sections ask). The positions are
read back after saving and exported, so that the scenario is checked
against the table.

PowerFactory functions: Operation Scenarios (IntScenario). Licence: base package + Scripting and Automation.
Whether switch positions are kept as operation-scenario data is 待我核对
(classes.scenario); if not, a Variation is needed instead.
"""

from pf_common import build_ids, main, set_switches


def body(ctx):
    ids = build_ids(ctx)
    switch_ids = ids["switch_bus_bus"] + ids["switch_cubicle"]
    ctx.require({"switch_bus_bus": ids["switch_bus_bus"], "switch_cubicle": ids["switch_cubicle"]})
    folder = ctx.app.GetProjectFolder(ctx.iface.v("folders.scenarios"))
    prefix = ctx.iface.v("project.scenario_prefix")
    f, w = ctx.writer("pkg1_scenarios.csv")
    for mode in ctx.read("modes.csv"):
        name = prefix + mode["mode_id"]
        existing = [s for s in folder.GetContents("*." + ctx.cls("scenario"), 1) if s.loc_name == name]
        scen = existing[0] if existing else folder.CreateObject(ctx.cls("scenario"), name)
        scen.Activate()
        wanted = {s: mode[s] == "1" for s in switch_ids}
        set_switches(ctx, wanted)
        scen.Save()
        scen.Deactivate()
        scen.Activate()  # read back what the scenario holds
        for s in switch_ids:
            w.writerow({"mode_id": mode["mode_id"], "scenario_name": name, "switch_id": s, "expected_closed": 1 if wanted[s] else 0,
                        "actual_closed": ctx.get(ctx.obj(s), "switch.closed")})
        scen.Deactivate()
    f.close()


if __name__ == "__main__":
    raise SystemExit(main("pkg1", body))
