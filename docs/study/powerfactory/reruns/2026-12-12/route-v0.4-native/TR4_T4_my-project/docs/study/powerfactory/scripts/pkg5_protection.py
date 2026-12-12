# -*- coding: utf-8 -*-
"""包 5：保护动作校验（未在 PowerFactory 中运行过）。

You set the relays and their setting groups in PowerFactory; this script
does not compute settings. For each mode of the cover, each formal event
(network after its automatic actions), each station bus as fault point and
each fault type, it runs PowerFactory's short circuit at the bus and reads
the tripping time of every relay (Short-Circuit Trace / Protection Audit
would be the built-in batch; the command name is 待我核对, so the script
uses the plain short circuit and the relays' own calculated tripping time).
pkg5_matrix.csv is the table "setting group x mode": faults, relays that
tripped, faults with no relay tripping, longest tripping time.

PowerFactory functions: Short-Circuit, protection devices (ElmRelay), optionally Protection Audit.
Licences: Scripting and Automation, Protection Functions.
"""

from pf_common import apply_event, build_ids, main, scenario

FAULTS = ("3psc", "2psc", "spgf")


def body(ctx):
    ids = build_ids(ctx)
    ctx.require(ids)
    relays = {r.loc_name: r for r in ctx.app.GetCalcRelevantObjects("*." + ctx.cls("relay"))}
    if not relays:
        from pf_common import Stop
        raise Stop("工程中没有继电器：请先在 PowerFactory 中配置保护与定值", [ctx.cls("relay")])
    station = [r["bus_id"] for r in ctx.read("build/bus.csv") if r["role"] == "station_main"]
    events = [e for e in ctx.read("contingencies.csv") if e["set"] == "formal"]
    shc = ctx.cmd("short_circuit")
    ft, wt = ctx.writer("pkg5_trips.csv")
    matrix = {}
    for mode in ctx.read("modes.csv"):
        mid = mode["mode_id"]
        scen = scenario(ctx, mid)
        scen.Activate()
        for ev in events:
            undo, allowed = apply_event(ctx, ev["event_id"], mid)
            if allowed:
                for b in station:
                    if b == ev["dead_bus"]:
                        continue
                    for fault in FAULTS:
                        shc.SetAttribute(ctx.opt("short_circuit.fault_type_attr"), ctx.opt("short_circuit.fault_types")[fault])
                        shc.SetAttribute(ctx.opt("short_circuit.location_attr"), ctx.obj(b))
                        if shc.Execute() != 0:
                            continue
                        tripped = False
                        for name, relay in relays.items():
                            t = ctx.get(relay, "relay.trip_time_s")
                            group = ctx.get(relay, "relay.setting_group")
                            cell = matrix.setdefault((str(group), mid), {"faults": set(), "relay_trips": 0, "no_trip": set(), "max": 0.0})
                            cell["faults"].add((ev["event_id"], b, fault))
                            if t is not None and 0 <= float(t) < 9999:
                                tripped = True
                                cell["relay_trips"] += 1
                                cell["max"] = max(cell["max"], float(t))
                                wt.writerow({"mode_id": mid, "fault_bus": b, "fault_type": fault + "@" + ev["event_id"], "relay_id": name,
                                             "setting_group": group, "trip_time_s": t})
                        if not tripped:
                            for (g, m), cell in matrix.items():
                                if m == mid:
                                    cell["no_trip"].add((ev["event_id"], b, fault))
            undo()
        scen.Deactivate()
    ft.close()
    fm, wm = ctx.writer("pkg5_matrix.csv")
    for (g, m) in sorted(matrix):
        cell = matrix[(g, m)]
        wm.writerow({"setting_group": g, "mode_id": m, "faults": len(cell["faults"]), "relay_trips": cell["relay_trips"],
                     "no_trip": len(cell["no_trip"]), "max_trip_time_s": cell["max"]})
    fm.close()


if __name__ == "__main__":
    raise SystemExit(main("pkg5", body))
