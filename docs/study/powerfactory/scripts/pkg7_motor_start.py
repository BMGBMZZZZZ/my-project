# -*- coding: utf-8 -*-
"""包 7：电动机起动（未在 PowerFactory 中运行过）。

For each of the 8 states before a motor start of step 2
(motor_start_states.csv: the motor at 0, the others as in the base section)
and each mode of the cover that the state's grid availability allows,
without contingency (framework 4.4): the state's dispatch, then
PowerFactory's static motor starting with the motor's starting current
(lrc_pu) and starting power factor (start_cos_phi) of build/motor.csv.
Exports the voltage of the motor's bus before and during the start and the
starting current. The engine's results are docs/study/results/e4/T4/motor_start.csv.

PowerFactory functions: Motor Starting (static). Licences: Scripting and Automation, Motor Starting Functions.
"""

from pf_common import apply_dispatch, build_ids, main, mode_switches, scenario, set_switches


def body(ctx):
    ids = build_ids(ctx)
    ctx.require(ids)
    loads = {r["load_id"]: r for r in ctx.read("build/load.csv")}
    motors = {r["motor_id"]: r for r in ctx.read("build/motor.csv")}
    gens = {r["gen_id"]: r["switch"] for r in ctx.read("build/synchronous_machine.csv")}
    cmd = ctx.cmd("motor_starting")
    f, w = ctx.writer("pkg7_motor.csv")
    for mode in ctx.read("modes.csv"):
        mid = mode["mode_id"]
        island = mode["pcc"] == "ISLAND"
        scen = scenario(ctx, mid)
        scen.Activate()
        for st in ctx.read("motor_start_states.csv"):
            if (st["availability_matched"] == "NONE") != island:
                continue
            set_switches(ctx, mode_switches(ctx, mid))
            set_switches(ctx, {sw: float(st[g + "_p_mw"]) != 0.0 for g, sw in gens.items()})
            apply_dispatch(ctx, st, loads, motors)
            motor = ctx.obj(st["motor"])
            bus = ctx.obj(motors[st["motor"]]["bus"])
            cmd.SetAttribute(ctx.opt("motor_starting.motor_attr"), motor)
            before = None
            if ctx.cmd("load_flow").Execute() == 0:
                before = ctx.get(bus, "bus.vm_pu")
            ok = cmd.Execute() == 0
            w.writerow({"state_id": st["state_id"], "mode_id": mid, "motor_id": st["motor"], "bus_id": motors[st["motor"]]["bus"],
                        "vm_before_pu": before if before is not None else "NA",
                        "vm_during_pu": ctx.get(bus, "bus.vm_pu") if ok else "NA",
                        "i_start_ka": ctx.get(motor, "motor.i_start_ka") if ok else "NA"})
        scen.Deactivate()
    f.close()


if __name__ == "__main__":
    raise SystemExit(main("pkg7", body))
