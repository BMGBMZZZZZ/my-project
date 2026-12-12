"""Native PowerFactory asymmetric RMS study of Scheme 2 bus-zone boundaries."""

import argparse
import cmath
from collections import Counter
import csv
import json
import math
from pathlib import Path
import sys
import traceback

HERE = Path(__file__).resolve().parent
OUT = HERE.parents[1]
ROOT = OUT.parent
FALLBACK = OUT / "tr4_remaining_20261211/s2_fallback"
S7 = OUT / "tr4_s7_f2_closure_20261211"
HARD = OUT / "tr4_s7_f2_hardcap_20261211"
sys.path[:0] = [str(p) for p in (FALLBACK, S7, S7 / "solver", HARD, OUT / "tr4_s7_relay_20261211")]
from native_fallback import Study, WORK, sha
from s7base import e, ns
from dual_sequence import configure_sequence
from terminal_projection import configure

ON = .500
TIMER = .030
STOP = .580
PICKUP_A = 100.
SLOPE = .20
CT_ERROR = .05
FAULT = {"LL": 1, "LG": 2, "LLG": 3, "3PH": 0}
RUNTIME = ROOT / "tmp/tr4_s2_native_runtime"


def build(app, pf, state, limit, guard, aligned_ground):
    model = Study(app, pf)
    if aligned_ground:
        # The archived transformer windings are Yd11. The dedicated NGR
        # supplies the HV earth path. Do not introduce a second path via YNd11.
        for transformer in model.trafo.values():
            transformer.typ_id.tr2cn_h = "Y"
            assert transformer.typ_id.tr2cn_h == "Y"
    model.variant = "ngr_finite_neg"
    run = model.apply(state, limit)
    assert run["valid"], run
    for breaker in model.breakers.values():
        breaker.idetail = 1
    for relay in model.relays.values():
        # Remove obsolete study-copy IOC outputs so their mechanical setting
        # cannot stack with the 60 ms of the replacement protection.
        assert relay.relay.Delete() in (0, None)

    base = e.fx.with_continuous_limit(app, True)
    stock = ns.template(app)
    devices = {}
    settings = {}
    for name, original in model.gen.items():
        if original.outserv:
            continue
        private = app.GetProjectFolder("equip").AddCopy(base, f"S2_Limit_{name}")
        device = ns.turn_on_gfm(app, model.grid, stock, private, original, name)
        conv, terminal, control, _ = device
        conv.Pmax_uc = conv.sgn
        block, info = configure_sequence(app, conv, terminal, control, .00025, .40, 0., .002)
        info.update(configure(block, guard=guard, knee=0.))
        ns.execute(app, pf, "Check " + name, block.Check, settings.setdefault("checks", []))
        devices[name] = device
        settings[name] = info

    types = model.equip.CreateObject("TypLod", "S2 Dynamic load")
    types.lodst = 0
    types.i_nln = 2
    types.aP = types.bP = types.aQ = types.bQ = 0.
    types.udmin = .70
    types.udmax = 1.6
    for load in model.loads.values():
        load.typ_id = types

    return model, devices, settings


def phase_current(row, tag):
    return tuple(cmath.rect(row[f"{tag}_{p}_A"], math.radians(row[f"{tag}_{p}_angle"]))
                 for p in "ABC")


def evaluated_zone(row, keys):
    branches = tuple(phase_current(row, tag) for tag in keys)
    sums = tuple(1000 * abs(sum(i)) for i in zip(*branches))
    rests = tuple(500 * sum(map(abs, i)) for i in zip(*branches))
    pickups = tuple(max(PICKUP_A, SLOPE * x) for x in rests)
    assure_trip = tuple(d - 2 * CT_ERROR * r - max(PICKUP_A, SLOPE * r * (1 + CT_ERROR))
                        for d, r in zip(sums, rests))
    assure_hold = tuple(max(PICKUP_A, SLOPE * r * (1 - CT_ERROR)) - d - 2 * CT_ERROR * r
                        for d, r in zip(sums, rests))
    return dict(difference_A=sums, restraint_A=rests, threshold_A=pickups,
                ideal_pickup=any(d >= s for d, s in zip(sums, pickups)),
                assured_trip_A=max(assure_trip), assured_hold_A=min(assure_hold))


def build_channels(model, devices):
    channels = []
    zone = {}
    for side, node in (("S1", model.buses["S1"]), ("S2", model.buses["S2"])):
        keys = []
        for tag in sorted(model.incidents(side)):
            breaker = model.breakers[tag]
            if not breaker.on_off:
                continue
            bus = "bus1" if breaker.bus1.GetParent() == node else "bus2"
            key = side + "_" + tag
            keys.append(key)
            for phase in "ABC":
                channels.append((breaker, f"m:I:{bus}:{phase}", f"{key}_{phase}_A"))
                channels.append((breaker, f"m:phii:{bus}:{phase}", f"{key}_{phase}_angle"))
        zone[side] = keys
    zone["Check"] = [key for keys in zone.values() for key in keys if not key.endswith("_BC35")]

    for name, (converter, _, _, _) in devices.items():
        for phase in "ABC":
            channels.append((converter, f"m:I:bus1:{phase}", f"{name}_{phase}_A"))
    for name, bus in ((name, model.buses[name]) for name in ("S1", "S2", "L1", "L2")):
        channels.append((bus, "m:u1", f"{name}_u1"))
        for phase in "ABC":
            channels.append((bus, f"m:u:{phase}", f"{name}_{phase}_V"))
            channels.append((bus, f"m:phiu:{phase}", f"{name}_{phase}_phase"))
    return channels, zone


def run_case(app, pf, model, devices, state, limit, point, fault, dt, resistance, folder):
    label = f"{state}_{point}_{fault}_{str(limit).replace('.', 'p')}_R{resistance:g}"
    log = dict(name=label, state=state, limit_In=limit, point=point, fault=fault,
               resistance_ohm=resistance, dt_s=dt, commands=[])
    try:
        app.ResetCalculation()
        for old in model.case.GetContents("S2_wave_*.ElmRes", 0):
            old.Delete()
        events = app.GetFromStudyCase("IntEvt")
        ns.reset_events(events)
        event = ns.fault(events, "S2_" + point + "_" + fault, model.buses[point], ON, FAULT[fault])
        event.R_f = resistance
        assert not events.GetContents("*.EvtSwitch", 1)

        ns.execute(app, pf, "ComLdf", model.ldf.Execute, log["commands"])
        requested = {name: ns.parameter_set(d, "A1", limit=limit) for name, d in devices.items()}
        for name, values in requested.items():
            values[6] = .025
            devices[name][2].params = values
        log["requested"] = requested

        channels, zones = build_channels(model, devices)
        log["boundaries"] = zones
        inc, sim = (app.GetFromStudyCase(key) for key in ("ComInc", "ComSim"))
        inc.iopt_sim, inc.iopt_net = "rms", "unsym"
        inc.dtgrd, inc.iopt_adapt, inc.tstart = dt, 0, 0.
        inc.p_event, sim.tstop = events, STOP
        for key in ("itrlx", "itrmx", "itrmxint"):
            inc.SetAttribute(key, max(inc.GetAttribute(key), 40))
        sheet = ns.monitor(app, inc, "S2_wave_" + point + "_" + fault, channels)
        ns.execute(app, pf, "ComInc", inc.Execute, log["commands"])
        ns.execute(app, pf, "ComSim", sim.Execute, log["commands"])
        vector = model.case.CreateObject("IntVec", "S2_rms_vector")
        rows = ns.read_wave(sheet, channels, vector)
        vector.Delete()
        log["end_s"] = rows[-1]["time_s"]
        adj = "S2" if point == "S1" else "S1"
        series = []
        for row in rows:
            data = {name: evaluated_zone(row, entries) for name, entries in zones.items()}
            series.append(dict(time_s=row["time_s"], **data))
        prefault = series[min(range(len(rows)), key=lambda k: abs(rows[k]["time_s"]-(ON-.010)))]
        sample = series[min(range(len(rows)), key=lambda k: abs(rows[k]["time_s"]-(ON+.040)))]
        mid = rows[min(range(len(rows)), key=lambda k: abs(rows[k]["time_s"]-(ON+.040)))]
        log["prefault"] = prefault
        log["measurement"] = sample
        log["phase_voltages_pu"] = {name: [mid[f"{name}_{p}_V"] for p in "ABC"] for name in ("S1", "S2")}
        log["source_port_max_A"] = {
            name: 1000 * max(row[f"{name}_{p}_A"] for row in rows if row["time_s"] > ON for p in "ABC")
            for name in devices
        }
        log["source_port_limit_A"] = {
            name: 1000 * limit * dev[0].sgn / (math.sqrt(3) * dev[1].uknom)
            for name, dev in devices.items()
        }
        log["numerical_warnings"] = sum(c["warning_count"] for c in log["commands"]
            if any("不收敛" in msg or "converg" in msg.lower() for msg in c["warnings"]))
        joined = model.breakers["BC35"].on_off
        log["zonal_rule_ok"] = (
            sample[point]["assured_trip_A"] > 0
            and sample[adj]["assured_hold_A"] > 0
            and (sample["Check"]["assured_trip_A"] > 0 if joined else True)
        ) if point in ("S1", "S2") else all(sample[z]["assured_hold_A"] > 0 for z in ("S1", "S2", "Check"))
        log["no_prefault_mismatch"] = all(prefault[z]["assured_hold_A"] > 0 for z in ("S1", "S2", "Check"))
        log["healthy_calculation"] = (
            not log["numerical_warnings"] and log["end_s"] >= STOP-dt
            and log["no_prefault_mismatch"]
            and all(max(values) < 2. for values in log["phase_voltages_pu"].values())
        )
        with (folder / (label + ".csv")).open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    except Exception as exc:
        log["error"] = str(exc)
        log["traceback"] = traceback.format_exc()
    ns.write_json(folder / (label + ".json"), log)
    print(label, log.get("healthy_calculation"), log.get("zonal_rule_ok"),
          log.get("numerical_warnings"), log.get("error"), flush=True)
    return log


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--metadata", action="store_true")
    parser.add_argument("--stock-ground", action="store_true")
    parser.add_argument("--dt", type=float, default=.0005)
    parser.add_argument("--guard", type=float, default=.0001)
    parser.add_argument("--resistance", nargs="+", type=float, default=[0.])
    parser.add_argument("--output", default="native")
    a = parser.parse_args()
    old = OUT / "tr4_full_closure_20261211/step78/S2_native_relays.pfd"
    paths = {"source_network": WORK / "S2-base/network.json", "baseline_pf": old}
    before = {key: sha(path) for key, path in paths.items()}
    folder = HERE / a.output
    folder.mkdir(parents=True, exist_ok=True)
    records = []
    selected = [("I01_ES2", 1.1), ("I01_2ESS", 1.1), ("Iopen_ES2_ES4", 1.1), ("I01_ES2", 1.5)]
    if a.pilot:
        selected = selected[:1]
    for state, limit in selected:
        with ns.engine(e.PF, RUNTIME, f"S2_{state}_") as (app, pf, db):
            print("Working database", db, flush=True)
            model, devices, settings = build(app, pf, state, limit, a.guard, not a.stock_ground)
            if a.metadata:
                from s2_bus_relay import inspect_metadata
                ns.write_json(folder / "metadata.json", inspect_metadata(model, devices))
                if not a.pilot:
                    break
            locs = ("S2",) if a.pilot else ("S1", "S2", "L1", "L2")
            faults = ("LL", "LG") if a.pilot else ("LL", "LG", "LLG", "3PH")
            for resistance in a.resistance:
                for point in locs:
                    for fault in faults:
                        result = run_case(app, pf, model, devices, state, limit, point, fault, a.dt, resistance, folder)
                        records.append({k: v for k, v in result.items() if k not in ("commands", "traceback")})
            if app.GetActiveProject():
                app.ResetCalculation()
                app.GetActiveProject().Deactivate()
    after = {key: sha(path) for key, path in paths.items()}
    assert before == after
    if a.metadata and not a.pilot:
        return
    counts = Counter((r.get("healthy_calculation"), r.get("zonal_rule_ok")) for r in records)
    ns.write_json(folder / "summary.json", dict(source_unchanged=True, source_sha256=after,
         counts={str(k): v for k, v in counts.items()}, settings=settings, archive_Yd11=not a.stock_ground, records=records))


if __name__ == "__main__":
    main()
