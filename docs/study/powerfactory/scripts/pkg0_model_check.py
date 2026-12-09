# -*- coding: utf-8 -*-
"""包 0：模型核对——固定注入潮流（未在 PowerFactory 中运行过）。

For each engine reference cell (reference/cells.csv): the switches, taps and
capacitors of reference/state.csv; branches out of service as
reference/branch.csv; the island reference (pf_role = slack) as the
reference machine / slack holding the voltage and angle of its bus in
reference/bus.csv; every other source, load and motor at the P and Q of the
reference; capacitors as switched. Load flow with automatic tap adjustment
and switched-shunt control off. Exports bus voltages, branch flows, source
outputs and losses for part 6 (pkg0 against the reference).

PowerFactory functions: Load Flow (ComLdf). Licence: Scripting and Automation.
"""

from pf_common import Stop, build_ids, main, set_capacitors, set_out_of_service, set_switches, set_taps, state_of, run_load_flow


def body(ctx):
    ids = build_ids(ctx)
    ctx.require(ids)
    switch_ids = ids["switch_bus_bus"] + ids["switch_cubicle"]
    cells = ctx.read("reference/cells.csv")
    states = {r["cell_id"]: r for r in ctx.read("reference/state.csv")}
    buses = {(r["cell_id"], r["bus_id"]): r for r in ctx.read("reference/bus.csv")}
    branches = ctx.read("reference/branch.csv")
    sources = ctx.read("reference/source.csv")
    loads = ctx.read("reference/load.csv")
    source_bus = {r["sgen_id"]: r["bus"] for r in ctx.read("build/static_generator.csv")}
    source_bus.update({r["gen_id"]: r["bus"] for r in ctx.read("build/synchronous_machine.csv")})
    source_bus.update({r["grid_id"]: r["bus"] for r in ctx.read("build/external_grid.csv")})
    kind = {i: k for k in ("static_generator", "synchronous_machine", "external_grid") for i in ids[k]}
    fb, wb = ctx.writer("pkg0_bus.csv")
    fr, wr = ctx.writer("pkg0_branch.csv")
    fs, ws = ctx.writer("pkg0_source.csv")
    fm, wm = ctx.writer("pkg0_summary.csv")
    for cell in cells:
        cid = cell["cell_id"]
        sw, taps, caps = state_of(states[cid], switch_ids, ids["transformer"], ids["shunt"])
        set_switches(ctx, sw)
        set_taps(ctx, taps)
        set_capacitors(ctx, caps)
        for r in branches:
            if r["cell_id"] == cid:
                set_out_of_service(ctx, [r["branch_id"]], r["in_service"] != "1")
        for r in sources:
            if r["cell_id"] != cid:
                continue
            o, k = ctx.obj(r["source_id"]), kind[r["source_id"]]
            set_out_of_service(ctx, [r["source_id"]], r["pf_role"] == "off")
            if r["pf_role"] == "off":
                continue
            bus = buses[(cid, source_bus[r["source_id"]])]
            if k == "external_grid":
                ctx.set(o, "external_grid.bus_type", ctx.attr("external_grid.slack"))
                ctx.set(o, "external_grid.v_setpoint_pu", float(bus["vm_pu"]))
                ctx.set(o, "external_grid.angle_degree", float(bus["va_degree"]))
            elif r["pf_role"] == "slack":
                ctx.set(o, "source.reference_machine", 1)
                ctx.set(o, "source.control_mode", ctx.attr("source.control_mode_v"))
                ctx.set(o, "source.v_setpoint_pu", float(bus["vm_pu"]))
                ctx.set(o, "source.angle_setpoint_degree", float(bus["va_degree"]))
            else:
                ctx.set(o, "source.reference_machine", 0)
                ctx.set(o, "source.control_mode", ctx.attr("source.control_mode_pq"))
                ctx.set(o, "source.p_set_mw", float(r["p_mw"]))
                ctx.set(o, "source.q_set_mvar", float(r["q_mvar"]))
        for r in loads:
            if r["cell_id"] != cid:
                continue
            o = ctx.obj(r["load_id"])
            set_out_of_service(ctx, [r["load_id"]], r["in_service"] != "1")
            if r["kind"] == "load":
                ctx.set(o, "load.p_mw", float(r["p_mw"]))
                ctx.set(o, "load.q_mvar", float(r["q_mvar"]))
            else:
                ctx.set(o, "motor.p_mw", float(r["p_mw"]))  # 待我核对: the motor's sign convention and whether Q can be fixed
                ctx.set(o, "motor.q_mvar", float(r["q_mvar"]))
        ok = run_load_flow(ctx, ["balanced", "auto_tap_off", "auto_shunt_off", "q_limits_off", "active_power_control_dispatch"])
        loss = 0.0
        if ok:
            for b in ids["bus"]:
                o = ctx.obj(b)
                wb.writerow({"cell_id": cid, "bus_id": b, "vm_pu": ctx.get(o, "bus.vm_pu"), "va_degree": ctx.get(o, "bus.va_degree"), "u_kv": ctx.get(o, "bus.u_kv")})
            for key, cls in (("line", "line"), ("transformer", "transformer")):
                for e in ids[cls]:
                    o = ctx.obj(e)
                    row = {"cell_id": cid, "branch_id": e}
                    for col in ("p_from_mw", "q_from_mvar", "p_to_mw", "q_to_mvar", "i_from_ka", "i_to_ka", "loading_percent", "loss_mw"):
                        row[col] = ctx.get(o, "%s.%s" % (key, col))
                    loss += float(row["loss_mw"] or 0.0)
                    wr.writerow(row)
            for s in kind:
                o = ctx.obj(s)
                prefix = "external_grid" if kind[s] == "external_grid" else "source"
                ws.writerow({"cell_id": cid, "source_id": s, "p_mw": ctx.get(o, prefix + ".p_mw"), "q_mvar": ctx.get(o, prefix + ".q_mvar")})
        wm.writerow({"cell_id": cid, "converged": 1 if ok else 0, "loss_mw": loss if ok else "NA"})
    for f in (fb, fr, fs, fm):
        f.close()


if __name__ == "__main__":
    raise SystemExit(main("pkg0", body))
