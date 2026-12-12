# -*- coding: utf-8 -*-
"""Run the native T4 controlled load flows and named contingency cases.

PowerFactory functions: ComLdf, ComSimoutage, ComOutage and EvtSwitch.
Licences: Scripting and Automation, Contingency Analysis.
"""
from pf_common import main
from controlled_matrix import calculate

EXPORTS = {
    "cases": "pkg2_cases.csv",
    "bus": "pkg2_bus.csv",
    "branch": "pkg2_branch.csv",
    "controls": "pkg2_controls.csv",
    "violations": "pkg2_violations.csv",
}


def limit_bands(ctx):
    """The limits of limits.csv this package compares with: voltage bands by level and tier, loading limits."""
    kv = {r["bus_id"]: float(r["vn_kv"]) for r in ctx.read("build/bus.csv")}
    station = {r["bus_id"] for r in ctx.read("build/bus.csv") if r["role"] == "station_main"}
    out = {"kv": kv, "station": station, "voltage": {}, "loading": {}}
    modes = {r["mode_id"]:r["pcc"] for r in ctx.read("modes.csv")}
    out["matched"] = {
        (section["section_id"],mode): ("NONE" if pcc=="ISLAND" else pcc+"_ONLY")
        in section["availability_matched"].split(";")
        for section in ctx.read("sections.csv") for mode,pcc in modes.items()
    }
    for r in ctx.read("limits.csv"):
        if r["criterion"] == "voltage":
            tier = r["config_key"].split(".")[1]
            out["voltage"][(tier, float(r["config_key"].split(".")[2]))] = (float(r["lower"]), float(r["upper"]))
        elif r["criterion"] in ("line_loading", "trafo_loading"):
            out["loading"][(r["criterion"], r["condition"], r["applies_to"])] = float(r["upper"])
    return out


def write_violations(writer, key, event_id, vm, loading, bands, ids):
    """The exported values outside the limits of limits.csv, listed (a comparison of numbers, not the project's verdict:
    the voltage tier follows both event and dispatch-match status from the handover)."""
    matched = bands["matched"][key["section_id"],key["mode_id"]]
    tier = "normal" if event_id == "NONE" and matched else "post_contingency"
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


def body(ctx):
    calculate(ctx, [])


if __name__ == "__main__":
    raise SystemExit(main("pkg2", body))
