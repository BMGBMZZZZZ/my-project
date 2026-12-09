# -*- coding: utf-8 -*-
"""包 2：带自动调压与电容器投切的潮流 + 预想事故分析（含事后自动动作）（未在 PowerFactory 中运行过）。

For each mode of the cover (its operation scenario from pkg1) and each of
the 42 sections: the section's dispatch, generator breakers by the
dispatch; Load Flow with automatic tap adjustment of the two main
transformers and switched-shunt control (PowerFactory's controllers, set by
you as in the build tables); off grid with the active power control of
the case (secondary / primary control, 待我核对 options.load_flow). Then
Contingency Analysis over contingencies.csv (formal 11 + supplementary 16):
each contingency a fault case with the outage and, as further switch
events, the automatic actions of post_actions.csv for this mode. Exports
the base and post-contingency bus voltages, branch loadings, controls, and
the violations against the limits you set in the command (equal to
limits.csv).

Differences that are expected and not repaired (part 2.2 of the function
map): the capacitor rules of framework 6.2, the BESS reactive sharing of
6.1, the PV curtailment of 6.1 are this project's rules, not PowerFactory's.

PowerFactory functions: Load Flow (ComLdf), Contingency Analysis (ComSimoutage, ComOutage, EvtOutage, EvtSwitch).
Licences: Scripting and Automation, Contingency Analysis.
"""

from pf_common import (Stop, apply_dispatch, build_ids, main, mode_switches, result_values, run_load_flow, scenario,
                       set_switches)

CONTROLS_ON = ["balanced", "auto_tap_on", "auto_shunt_on", "active_power_control_secondary"]


def limit_bands(ctx):
    """The limits of limits.csv this package compares with: voltage bands by level and tier, loading limits."""
    kv = {r["bus_id"]: float(r["vn_kv"]) for r in ctx.read("build/bus.csv")}
    station = {r["bus_id"] for r in ctx.read("build/bus.csv") if r["role"] == "station_main"}
    out = {"kv": kv, "station": station, "voltage": {}, "loading": {}}
    for r in ctx.read("limits.csv"):
        if r["criterion"] == "voltage":
            tier = r["config_key"].split(".")[1]
            out["voltage"][(tier, float(r["config_key"].split(".")[2]))] = (float(r["lower"]), float(r["upper"]))
        elif r["criterion"] in ("line_loading", "trafo_loading"):
            out["loading"][(r["criterion"], r["condition"], r["applies_to"])] = float(r["upper"])
    return out


def write_violations(writer, key, event_id, vm, loading, bands, ids):
    """The exported values outside the limits of limits.csv, listed (a comparison of numbers, not the project's verdict:
    the tier rule "post-contingency or not re-dispatched" of framework 4.2 is applied only by event here)."""
    tier = "normal" if event_id == "NONE" else "post_contingency"
    for b, v in vm.items():
        if v is None or b not in bands["station"]:
            continue
        lo, hi = bands["voltage"][(tier, bands["kv"][b])]
        if not lo <= float(v) <= hi:
            writer.writerow({**key, "event_id": event_id, "element_id": b, "quantity": "vm_pu", "value": v, "limit": "%g..%g (%s)" % (lo, hi, tier),
                             "as_reported_by": "PowerFactory value vs limits.csv"})
    for b, v in loading.items():
        if v is None:
            continue
        crit = "line_loading" if b in ids["line"] else "trafo_loading"
        limit = None
        for (c, cond, applies), value in bands["loading"].items():
            if c != crit:
                continue
            if crit == "trafo_loading" and event_id != "NONE" and b in applies.split():
                limit = value
                break
            if limit is None and (crit == "line_loading" or cond == "无事故"):
                limit = value
        if limit is not None and float(v) > limit:
            writer.writerow({**key, "event_id": event_id, "element_id": b, "quantity": "loading_percent", "value": v, "limit": limit,
                             "as_reported_by": "PowerFactory value vs limits.csv"})


def make_contingencies(ctx, mode_id, events, actions_by_event):
    """One fault case per event in the contingency folder, rebuilt for the mode."""
    folder_name = "%s_%s" % (ctx.iface.v("project.contingency_folder"), mode_id)
    case = ctx.app.GetActiveStudyCase()
    old = case.GetContents(folder_name)
    for o in old:
        o.Delete()
    folder = case.CreateObject(ctx.iface.v("folders.folder_class"), folder_name)
    made = {}
    for ev in events:
        outage = folder.CreateObject(ctx.cls("contingency"), ev["event_id"])
        for e in ev["elements"].split() if ev["kind"] != "bus" else []:
            evt = outage.CreateObject(ctx.cls("event_outage"), "out_" + e)
            ctx.set(evt, "event.target", ctx.obj(e))
        for sid, closed in actions_by_event.get(ev["event_id"], {}).items():
            evt = outage.CreateObject(ctx.cls("event_switch"), ("close_" if closed else "open_") + sid)
            ctx.set(evt, "event.target", ctx.obj(sid))
            ctx.set(evt, "event.switch_action", 1 if closed else 0)
        made[ev["event_id"]] = outage
    return folder, made


def body(ctx):
    ids = build_ids(ctx)
    ctx.require(ids)
    events = ctx.read("contingencies.csv")
    sections = ctx.read("sections.csv")
    loads = {r["load_id"]: r for r in ctx.read("build/load.csv")}
    motors = {r["motor_id"]: r for r in ctx.read("build/motor.csv")}
    station = [r["bus_id"] for r in ctx.read("build/bus.csv")]
    branches = {b: ctx.obj(b) for b in ids["line"] + ids["transformer"]}
    buses = {b: ctx.obj(b) for b in station}
    grids = ids["external_grid"]
    files = {n: ctx.writer(n) for n in ("pkg2_cases.csv", "pkg2_bus.csv", "pkg2_branch.csv", "pkg2_controls.csv", "pkg2_violations.csv")}
    w = {n: f[1] for n, f in files.items()}
    bands = limit_bands(ctx)
    for mode in ctx.read("modes.csv"):
        mid = mode["mode_id"]
        scen = scenario(ctx, mid)
        scen.Activate()
        actions = {}
        for ev in events:
            per = {}
            for r in ctx.read("post_actions.csv"):
                if r["event_id"] == ev["event_id"] and r["mode_id"] == mid and r["action"] in ("open", "close"):
                    per[r["switch"]] = r["action"] == "close"
            actions[ev["event_id"]] = per
        folder, made = make_contingencies(ctx, mid, events, actions)
        gens = {r["gen_id"]: r["switch"] for r in ctx.read("build/synchronous_machine.csv")}
        for sec in sections:
            set_switches(ctx, mode_switches(ctx, mid))
            set_switches(ctx, {sw: float(sec[g + "_p_mw"]) != 0.0 for g, sw in gens.items()})
            apply_dispatch(ctx, sec, loads, motors)
            ok = run_load_flow(ctx, CONTROLS_ON)
            key = {"section_id": sec["section_id"], "mode_id": mid}
            grid_p = sum(float(ctx.get(ctx.obj(g), "external_grid.p_mw") or 0.0) for g in grids) if ok else "NA"
            grid_q = sum(float(ctx.get(ctx.obj(g), "external_grid.q_mvar") or 0.0) for g in grids) if ok else "NA"
            loss = sum(float(ctx.get(o, ("line" if b in ids["line"] else "transformer") + ".loss_mw") or 0.0) for b, o in branches.items()) if ok else "NA"
            w["pkg2_cases.csv"].writerow({**key, "event_id": "NONE", "converged": int(ok), "loss_mw": loss, "grid_p_mw": grid_p, "grid_q_mvar": grid_q})
            if ok:
                for b, o in buses.items():
                    w["pkg2_bus.csv"].writerow({**key, "event_id": "NONE", "bus_id": b, "vm_pu": ctx.get(o, "bus.vm_pu")})
                for b, o in branches.items():
                    w["pkg2_branch.csv"].writerow({**key, "event_id": "NONE", "branch_id": b,
                                                   "loading_percent": ctx.get(o, ("line" if b in ids["line"] else "transformer") + ".loading_percent")})
                for t in ids["transformer"]:
                    w["pkg2_controls.csv"].writerow({**key, "event_id": "NONE", "element_id": t, "quantity": "tap_pos", "value": ctx.get(ctx.obj(t), "transformer.tap_pos")})
                for c in ids["shunt"]:
                    w["pkg2_controls.csv"].writerow({**key, "event_id": "NONE", "element_id": c, "quantity": "steps", "value": ctx.get(ctx.obj(c), "shunt.steps")})
                write_violations(w["pkg2_violations.csv"], key, "NONE",
                                 {b: ctx.get(o, "bus.vm_pu") for b, o in buses.items()},
                                 {b: ctx.get(o, ("line" if b in ids["line"] else "transformer") + ".loading_percent") for b, o in branches.items()}, bands, ids)
            # contingency analysis from this base case
            ca = ctx.cmd("contingency_analysis")
            ctx.set_options(ca, "contingency.multiple_time_phases")
            ctx.set(ca, "command.contingencies", folder)
            if ca.Execute() != 0:
                for ev in events:
                    w["pkg2_cases.csv"].writerow({**key, "event_id": ev["event_id"], "converged": 0, "loss_mw": "NA", "grid_p_mw": "NA", "grid_q_mvar": "NA"})
                continue
            res = ca.GetAttribute(ctx.opt("contingency.result_object"))
            # rows of the result object are the contingencies in the order of the folder (待我核对)
            order = [ev["event_id"] for ev in events]
            vm = result_values(ctx, res, buses, "bus.vm_pu")
            ld = result_values(ctx, res, {b: o for b, o in branches.items() if b in ids["line"]}, "line.loading_percent")
            ld.update(result_values(ctx, res, {b: o for b, o in branches.items() if b in ids["transformer"]}, "transformer.loading_percent"))
            for row, eid in enumerate(order):
                here = {b: v for (r, b), v in vm.items() if r == row}
                w["pkg2_cases.csv"].writerow({**key, "event_id": eid, "converged": int(bool(here)), "loss_mw": "NA", "grid_p_mw": "NA", "grid_q_mvar": "NA"})
                for b, v in here.items():
                    w["pkg2_bus.csv"].writerow({**key, "event_id": eid, "bus_id": b, "vm_pu": v})
                for (r, b), v in ld.items():
                    if r == row:
                        w["pkg2_branch.csv"].writerow({**key, "event_id": eid, "branch_id": b, "loading_percent": v})
                write_violations(w["pkg2_violations.csv"], key, eid, here, {b: v for (r, b), v in ld.items() if r == row}, bands, ids)
        scen.Deactivate()
    for f, _ in files.values():
        f.close()


if __name__ == "__main__":
    raise SystemExit(main("pkg2", body))
