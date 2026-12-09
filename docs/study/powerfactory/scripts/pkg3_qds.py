# -*- coding: utf-8 -*-
"""包 3：全年准动态仿真（未在 PowerFactory 中运行过）。

The hourly element curves of hourly/element_p_y0001.csv (Y0001; shares of
allocation.json; motors split as split_motor.py; mode of each hour = the
preferred mode without contingency for the hour's STATE) become time
characteristics read from a CSV file, one column per element; loads and
motors are given positive (PowerFactory's consumption sign), so the script
writes a PowerFactory copy of the file with those columns negated. Quasi-
Dynamic Simulation over 8,760 one-hour steps with the load-flow controls of
the case (automatic taps, switched shunts). Exports the hourly bus
voltages, branch loadings, tap positions and capacitor steps, and counts:
hours outside the limits of limits.csv, tap changes, capacitor switchings.

The year runs in one mode: the hours of Y0001 are all STATE G -> T4-M19.
If the curve file names more than one mode, the script stops: a mode
calendar needs PowerFactory's planned outages / variations, not set here.

Whether the tap and capacitor positions of one step carry into the next
(control state memory, framework 8.4 step 5) is PowerFactory's QDS
behaviour, 待我核对 (function map row 8).

PowerFactory functions: Quasi-Dynamic Simulation (ComStatsim), time characteristics (ChaTime / ChaVecFile).
Licences: Scripting and Automation, Quasi-Dynamic Simulation.
"""

import csv
import os

from pf_common import Stop, build_ids, main, result_values, scenario, set_switches, mode_switches


def pf_copy(ctx, rows, loads_and_motors):
    path = os.path.join(ctx.exports, "pkg3_hourly_input_pf.csv")
    cols = [c for c in rows[0] if c.endswith("_p_mw")]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["hour", *cols])
        for r in rows:
            w.writerow([r["hour"], *[(-float(r[c]) if c[:-5] in loads_and_motors else float(r[c])) for c in cols]])
    return path, cols


def body(ctx):
    ids = build_ids(ctx)
    ctx.require(ids)
    rows = ctx.read("hourly/element_p_y0001.csv")
    modes = sorted({r["mode_id"] for r in rows})
    if len(modes) != 1:
        raise Stop("逐时曲线涉及多个方式，本脚本只做单一方式的全年仿真", modes)
    scen = scenario(ctx, modes[0])
    scen.Activate()
    set_switches(ctx, mode_switches(ctx, modes[0]))
    load_ids = set(ids["load"]) | set(ids["motor"])
    path, cols = pf_copy(ctx, rows, load_ids)
    folder_name = ctx.iface.v("project.characteristic_folder")
    lib = ctx.app.GetProjectFolder(ctx.iface.v("folders.characteristics"))
    for o in lib.GetContents(folder_name):
        o.Delete()
    folder = lib.CreateObject(ctx.iface.v("folders.folder_class"), folder_name)
    for n, col in enumerate(cols, start=2):
        e = col[:-5]
        if e.startswith("GRID_"):
            continue  # the external grid balances
        cha = folder.CreateObject(ctx.cls("characteristic_file"), e)
        ctx.set(cha, "characteristic.file", path)
        ctx.set(cha, "characteristic.column", n)
        ctx.set(cha, "characteristic.usage", ctx.attr("characteristic.usage_absolute"))
        attr = ctx.attr("load.p_mw") if e in ids["load"] else (ctx.attr("motor.p_mw") if e in ids["motor"] else ctx.attr("source.p_set_mw"))
        ctx.set(ctx.obj(e).CreateObject(ctx.attr("characteristic.reference_class"), attr), "characteristic.reference_target", cha)
    qds = ctx.cmd("quasi_dynamic")
    qds.SetAttribute(ctx.opt("quasi_dynamic.start"), 0)
    qds.SetAttribute(ctx.opt("quasi_dynamic.end"), 8759)
    qds.SetAttribute(ctx.opt("quasi_dynamic.step"), 1)
    if qds.Execute() != 0:
        raise Stop("准动态仿真没有完成", [modes[0]])
    res = ctx.get(qds, "command.result_object")
    buses = {b: ctx.obj(b) for b in ids["bus"]}
    lines = {b: ctx.obj(b) for b in ids["line"]}
    trafos = {b: ctx.obj(b) for b in ids["transformer"]}
    caps = {c: ctx.obj(c) for c in ids["shunt"]}
    vm = result_values(ctx, res, buses, "bus.vm_pu")
    ld = result_values(ctx, res, lines, "line.loading_percent")
    ld.update(result_values(ctx, res, trafos, "transformer.loading_percent"))
    taps = result_values(ctx, res, trafos, "transformer.tap_pos")
    steps = result_values(ctx, res, caps, "shunt.steps")
    fb, wb = ctx.writer("pkg3_hourly_bus.csv")
    for (h, b), v in sorted(vm.items()):
        wb.writerow({"hour": h, "bus_id": b, "vm_pu": v})
    fb.close()
    fr, wr = ctx.writer("pkg3_hourly_branch.csv")
    for (h, b), v in sorted(ld.items()):
        wr.writerow({"hour": h, "branch_id": b, "loading_percent": v})
    fr.close()
    fc, wc = ctx.writer("pkg3_hourly_controls.csv")
    for (h, e), v in sorted(taps.items()):
        wc.writerow({"hour": h, "element_id": e, "quantity": "tap_pos", "value": v})
    for (h, e), v in sorted(steps.items()):
        wc.writerow({"hour": h, "element_id": e, "quantity": "steps", "value": v})
    fc.close()
    # counts from the exported series (no PowerFactory algorithm repeated: comparisons and differences of numbers)
    kv = {r["bus_id"]: float(r["vn_kv"]) for r in ctx.read("build/bus.csv")}
    station = {r["bus_id"] for r in ctx.read("build/bus.csv") if r["role"] == "station_main"}
    band = {float(r["config_key"].split(".")[2]): (float(r["lower"]), float(r["upper"])) for r in ctx.read("limits.csv")
            if r["criterion"] == "voltage" and r["config_key"].startswith("voltage.normal.")}
    line_max = next(float(r["upper"]) for r in ctx.read("limits.csv") if r["criterion"] == "line_loading")
    trafo_max = next(float(r["upper"]) for r in ctx.read("limits.csv") if r["criterion"] == "trafo_loading" and r["condition"] == "无事故")
    fs, ws = ctx.writer("pkg3_summary.csv")
    for b in sorted(station):
        lo, hi = band[kv[b]]
        n = sum(1 for (h, x), v in vm.items() if x == b and v is not None and not lo <= v <= hi)
        ws.writerow({"item": "hours_outside_normal_voltage_band", "element_id": b, "value": n, "unit": "h"})
    for b in sorted({x for _, x in ld}):
        limit = line_max if b in lines else trafo_max
        n = sum(1 for (h, x), v in ld.items() if x == b and v is not None and v > limit)
        ws.writerow({"item": "hours_above_loading_limit", "element_id": b, "value": n, "unit": "h"})
    for series, item in ((taps, "tap_changes"), (steps, "capacitor_switchings")):
        for e in sorted({x for _, x in series}):
            values = [v for (h, x), v in sorted(series.items()) if x == e]
            ws.writerow({"item": item, "element_id": e, "value": sum(1 for a, b in zip(values, values[1:]) if a != b), "unit": "次"})
    fs.close()
    scen.Deactivate()


if __name__ == "__main__":
    raise SystemExit(main("pkg3", body))
