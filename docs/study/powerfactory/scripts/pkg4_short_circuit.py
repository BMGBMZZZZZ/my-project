# -*- coding: utf-8 -*-
"""包 4：三相与不对称短路（未在 PowerFactory 中运行过）。

For each mode of the cover and each formal event (network after the event
and its automatic actions, post_actions.csv), for each choice of sources of
sc_generator_choices.csv (grid connected: generators out; off grid: one
generator per island, each choice computed): IEC 60909-0:2016 short circuit
at every 35 kV and 10 kV bus the engine scans, fault types three-phase,
two-phase, two-phase-to-earth, single-phase-to-earth, maximum and minimum
case. Converters as current sources with k of build/static_generator.csv
(k_sc_pu x sc_contribution_factor). Single-phase earth faults in the
isolated-neutral parts (10 kV always, 35 kV grid connected) are also run
with the complete method, and the earth-fault quantities are exported as
PowerFactory gives them. pkg4_envelope.csv keeps per bus the largest
current of the choices for the maximum case and the smallest for the
minimum case.

The engine adds converter k·In to the voltage-source part as magnitudes (an
upper bound); PowerFactory adds phasors. The difference is expected.

PowerFactory functions: Short-Circuit (ComShc), IEC 60909 2016 and complete method; Static Generator short-circuit model.
Licence: base package + Scripting and Automation.
"""

from pf_common import Stop, apply_event, build_ids, main, scenario, set_out_of_service

FAULTS = ("3psc", "2psc", "2pgf", "spgf")


def body(ctx):
    ids = build_ids(ctx)
    ctx.require(ids)
    choices = ctx.read("sc_generator_choices.csv")
    sgen = ctx.read("build/static_generator.csv")
    buses = sorted({r["bus_id"] for r in ctx.read("reference/sc_max.csv") if r["bus_id"] != "-"})
    kv = {r["bus_id"]: float(r["vn_kv"]) for r in ctx.read("build/bus.csv")}
    for r in sgen:  # converter short-circuit contribution
        o = ctx.obj(r["sgen_id"])
        ctx.set(o, "static_generator_sc.k_factor", float(r["k_sc_pu"]) * float(r["sc_contribution_factor"]))
    events = [e for e in ctx.read("contingencies.csv") if e["set"] == "formal"]
    fa, wa = ctx.writer("pkg4_sc.csv")
    envelope = {}
    shc = ctx.cmd("short_circuit")
    for mode in ctx.read("modes.csv"):
        mid = mode["mode_id"]
        scen = scenario(ctx, mid)
        scen.Activate()
        for ev in events:
            undo, allowed = apply_event(ctx, ev["event_id"], mid)
            for case in ("max", "min"):
                rows = [c for c in choices if c["mode_id"] == mid and c["event_id"] == ev["event_id"] and c["case"] == case]
                if not allowed or not rows or rows[0]["allowed"] != "1":
                    continue
                set_out_of_service(ctx, ids["motor"], case == "min")  # framework 4.3: motors out for the minimum
                for ch in rows:
                    on = set(ch["generators_in_service"].split()) - {"-"}
                    set_out_of_service(ctx, ids["synchronous_machine"], True)
                    set_out_of_service(ctx, sorted(on), False)
                    for method, opt in (("IEC60909-2016", "method_iec"), ("complete", "method_complete")):
                        ctx.set_options(shc, "short_circuit." + opt)
                        if method == "IEC60909-2016":
                            ctx.set_options(shc, "short_circuit.iec_edition_2016")
                            ctx.set_options(shc, "short_circuit.kappa_method_c")
                        ctx.set_options(shc, "short_circuit.case_" + case)
                        for fault in FAULTS:
                            if method == "complete" and fault != "spgf":
                                continue  # the complete method only for the earth-fault quantities
                            shc.SetAttribute(ctx.opt("short_circuit.fault_type_attr"), ctx.opt("short_circuit.fault_types")[fault])
                            for b in buses:
                                o = ctx.obj(b)
                                shc.SetAttribute(ctx.opt("short_circuit.location_attr"), o)
                                ok = shc.Execute() == 0
                                row = {"mode_id": mid, "event_id": ev["event_id"], "bus_id": b, "fault_type": fault, "case": case, "method": method,
                                       "ik_ka": o.GetAttribute(ctx.opt("short_circuit.result_ik_ka")) if ok else "NA",
                                       "ip_ka": o.GetAttribute(ctx.opt("short_circuit.result_ip_ka")) if ok else "NA",
                                       "i3i0_ka": o.GetAttribute(ctx.opt("short_circuit.result_3i0_ka")) if ok and fault in ("spgf", "2pgf") else "NA",
                                       "generator_choice": ch["generators_in_service"]}
                                wa.writerow(row)
                                if ok:
                                    k = (mid, ev["event_id"], b, fault, case, method)
                                    old = envelope.get(k)
                                    better = old is None or (float(row["ik_ka"]) > float(old["ik_ka"]) if case == "max" else float(row["ik_ka"]) < float(old["ik_ka"]))
                                    if better:
                                        envelope[k] = row
                set_out_of_service(ctx, ids["motor"], False)
                set_out_of_service(ctx, ids["synchronous_machine"], False)
            undo()
        scen.Deactivate()
    fa.close()
    fe, we = ctx.writer("pkg4_envelope.csv")
    for k in sorted(envelope):
        r = envelope[k]
        we.writerow({c: r[c] for c in ("mode_id", "event_id", "bus_id", "fault_type", "case", "method", "ik_ka", "ip_ka", "i3i0_ka")})
    fe.close()


if __name__ == "__main__":
    raise SystemExit(main("pkg4", body))
