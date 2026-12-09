# -*- coding: utf-8 -*-
"""包 6：静态电压稳定——PV 曲线（未在 PowerFactory 中运行过）。

For each mode of the cover and each section that the mode is used for
without contingency (sections.csv, availability matched to the mode's
PCC: MINE/NEW -> grid-connected sections, ISLAND -> islanded sections):
the section's dispatch, then PowerFactory's PV curve calculation, all loads
scaled by one factor at constant power factor, sources as in the case
(framework 5.2 / configuration voltage_stability: load growth
"all_loads_same_factor_constant_power_factor", controls frozen at the base
state). Exports the curve of every station bus and the nose point.

The engine's margin (E6, bisection on the load factor, record only) is a
different procedure; no engine comparison is made here.

PowerFactory functions: PV curves (Transmission Network Tools). Licences: Scripting and Automation, Transmission Network Tools.
"""

from pf_common import apply_dispatch, build_ids, main, mode_switches, scenario, set_switches


def body(ctx):
    ids = build_ids(ctx)
    ctx.require(ids)
    loads = {r["load_id"]: r for r in ctx.read("build/load.csv")}
    motors = {r["motor_id"]: r for r in ctx.read("build/motor.csv")}
    station = [r["bus_id"] for r in ctx.read("build/bus.csv") if r["role"] == "station_main"]
    gens = {r["gen_id"]: r["switch"] for r in ctx.read("build/synchronous_machine.csv")}
    pv = ctx.cmd("pv_curves")
    fc, wc = ctx.writer("pkg6_pv.csv")
    fn, wn = ctx.writer("pkg6_nose.csv")
    for mode in ctx.read("modes.csv"):
        mid = mode["mode_id"]
        island = mode["pcc"] == "ISLAND"
        scen = scenario(ctx, mid)
        scen.Activate()
        for sec in ctx.read("sections.csv"):
            if (sec["availability_matched"] == "NONE") != island:
                continue
            set_switches(ctx, mode_switches(ctx, mid))
            set_switches(ctx, {sw: float(sec[g + "_p_mw"]) != 0.0 for g, sw in gens.items()})
            apply_dispatch(ctx, sec, loads, motors)
            pv.SetAttribute(ctx.opt("pv_curves.scale_attr"), ctx.opt("pv_curves.scale_all_loads"))
            if pv.Execute() != 0:
                wn.writerow({"mode_id": mid, "section_id": sec["section_id"], "load_scale_max": "NA", "critical_bus": "NA"})
                continue
            res = ctx.get(pv, "command.result_object")
            getattr(res, ctx.attr("result.load"))()
            n = getattr(res, ctx.attr("result.rows"))()
            scale_col = getattr(res, ctx.attr("result.find_column"))(pv, ctx.opt("pv_curves.scale_variable"))
            worst = (None, None)
            for row in range(n):
                _, scale = getattr(res, ctx.attr("result.get_value"))(row, scale_col)
                for b in station:
                    col = getattr(res, ctx.attr("result.find_column"))(ctx.obj(b), ctx.attr("bus.vm_pu"))
                    if col < 0:
                        continue
                    _, vm = getattr(res, ctx.attr("result.get_value"))(row, col)
                    wc.writerow({"mode_id": mid, "section_id": sec["section_id"], "step": row, "load_scale": scale, "bus_id": b, "vm_pu": vm})
                    if worst[0] is None or scale > worst[0] or (scale == worst[0] and vm < worst[1][1]):
                        worst = (scale, (b, vm))
            wn.writerow({"mode_id": mid, "section_id": sec["section_id"], "load_scale_max": worst[0] if worst[0] is not None else "NA",
                         "critical_bus": worst[1][0] if worst[1] else "NA"})
        scen.Deactivate()
    fc.close()
    fn.close()


if __name__ == "__main__":
    raise SystemExit(main("pkg6", body))
