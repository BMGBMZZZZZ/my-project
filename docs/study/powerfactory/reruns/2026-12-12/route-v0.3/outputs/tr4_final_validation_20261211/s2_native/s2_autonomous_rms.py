"""Run 87B DSL with PF measured phasors, internal events, and actual contacts."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path
import traceback

import s2_native_rms as bench
from s2_bus_relay import create_relay, inspect_metadata

STOP = 1.200
OPEN_DELAY = .060
CUT = {"S1": "S2", "S2": "S1"}


def experiment(app, pf, bank, devices, test, settings, result_dir, dt):
    point, fault, variant, failed, rf = test
    name = f"{point}_{fault}_{variant}_{failed or 'ok'}_R{rf:g}"
    log = dict(name=name, point=point, fault=fault, variant=variant,
               failed=failed, resistance_ohm=rf, step_s=dt, commands=[],
               dsl_event_delay_s=settings.get("dsl_event_delay_s", .060))
    # Restore physical contacts from the initial state without changing the source controls.
    try:
        app.ResetCalculation()
        events = app.GetFromStudyCase("IntEvt")
        bench.ns.reset_events(events)
        fault_event = bench.ns.fault(events, "Fault_" + point, bank.buses[point], bench.ON, bench.FAULT[fault])
        fault_event.R_f = rf
        channels, active_zones = bench.build_channels(bank, devices)
        relay, definition, frame, cts, groups = create_relay(bank, devices, name, variant, failed, log, settings)
        log["input_study_events"] = [x.loc_name + "." + x.GetClassName() for x in events.GetContents("*", 0)]
        assert not events.GetContents("*.EvtSwitch", 1)
        outputs = "trip1 trip2 backup failure id1 id2 idCheck iFailed".split()
        for key in outputs:
            channels.append((relay, "s:" + key, key))
        switched = {key for key, switch in bank.breakers.items() if switch.on_off}
        for key in sorted(switched):
            channels.append((bank.breakers[key], "m:closed", "closed_" + key))

        bench.ns.execute(app, pf, "87B BlkDef.Check", definition.Check, log["commands"])
        bench.ns.execute(app, pf, "ComLdf", bank.ldf.Execute, log["commands"])
        params = {key: bench.ns.parameter_set(device, "A1", limit=1.1) for key, device in devices.items()}
        for key, vector in params.items():
            vector[6] = .025
            devices[key][2].params = vector

        inc, sim = (app.GetFromStudyCase(key) for key in ("ComInc", "ComSim"))
        inc.iopt_sim, inc.iopt_net = "rms", "unsym"
        inc.dtgrd, inc.iopt_adapt, inc.tstart, inc.p_event = dt, 0, 0., events
        for key in ("itrlx", "itrmx", "itrmxint"):
            inc.SetAttribute(key, max(inc.GetAttribute(key), 40))
        sheet = bench.ns.monitor(app, inc, "S2_closed_" + name, channels)
        bench.ns.execute(app, pf, "ComInc", inc.Execute, log["commands"])
        for stop in (.550, .615, .720, .880, STOP):
            sim.tstop = stop
            bench.ns.execute(app, pf, f"ComSim {stop}", sim.Execute, log["commands"])
            print(name, "through", stop, flush=True)
            bench.ns.write_json(result_dir / (name + ".progress.json"), log)

        vector = bank.case.CreateObject("IntVec", "S2_Readback")
        rows = bench.ns.read_wave(sheet, channels, vector)
        vector.Delete()
        log["end_s"] = rows[-1]["time_s"]
        log["opens_s"] = {key: next((r["time_s"] - bench.ON for r in rows if r["closed_" + key] < .5), None)
                          for key in sorted(switched)}
        log["on_s"] = {key: next((r["time_s"] - bench.ON for r in rows if r[key] > .5), None)
                       for key in ("trip1", "trip2", "backup", "failure")}
        log["generated_event_times"] = [
            dict(name=obj.loc_name, target=obj.p_target.loc_name, time_s=obj.time)
            for obj in events.GetContents("*.EvtSwitch", 1)]
        log["numerical_warnings"] = sum(c["warning_count"] for c in log["commands"]
            if any("不收敛" in msg or "converg" in msg.lower() for msg in c["warnings"]))
        fresh = rows[-1]
        log["end_bus_u1_pu"] = {side: fresh[f"{side}_u1"] for side in ("S1", "S2", "L1", "L2")}
        log["peak_phase_current_A"] = {
            key: 1000 * max(r[f"{key}_{p}_A"] for p in "ABC" for r in rows if r["time_s"] > bench.ON)
            for key in devices}
        log["limit_A"] = {
            key: 1100 * dev[0].sgn / (bench.math.sqrt(3) * dev[1].uknom) for key, dev in devices.items()
        }

        logs = []
        for row in rows:
            zones = {side: bench.evaluated_zone(row, branches) for side, branches in active_zones.items()}
            logs.append(dict(time_s=row["time_s"], **zones))
        base = logs[min(range(len(rows)), key=lambda t: abs(rows[t]["time_s"] - .490))]
        fault = logs[min(range(len(rows)), key=lambda t: abs(rows[t]["time_s"] - .520))]
        log["prefault_zones"] = base
        log["fault_zones"] = fault
        log["pick_comparison"] = []
        probes = ((.490, "prefault"), (.520, "fault_prior_to_first_trip"))
        for t, label in probes:
            at = min(range(len(rows)), key=lambda k: abs(rows[k]["time_s"] - t))
            row, values = rows[at], logs[at]
            for dsl, side in (("id1", "S1"), ("id2", "S2"), ("idCheck", "Check")):
                measured = max(values[side]["difference_A"])
                log["pick_comparison"].append(dict(instant=label, side=side, dsl_diff_A=1000 * row[dsl],
                    external_diff_A=measured, discrepancy_A=1000 * row[dsl] - measured))

        trips = set(k for k, t in log["on_s"].items() if t is not None)
        opens = {k for k, t in log["opens_s"].items() if t is not None}
        primary = {"trip" + point[-1]}
        expected_times = {}
        if point not in CUT:
            wanted, contacts = set(), set()
        else:
            local = {key.removeprefix(point + "_") for key in active_zones[point]}
            adjacent = {key.removeprefix(CUT[point] + "_") for key in active_zones[CUT[point]]}
            if variant == "refusal":
                wanted, contacts = {"backup"}, local | adjacent
                expected_times["backup"] = .23
            elif failed:
                wanted = primary | {"failure"}
                expected_times.update({next(iter(primary)): .030, "failure": .280})
                contacts = (local - {failed}) | ((adjacent - {"BC35"}) if failed == "BC35" else {"REMOTE_" + failed})
            else:
                wanted, contacts = primary, local
                expected_times[next(iter(primary))] = .030
        log["expected_contacts"] = sorted(contacts)
        log["switch_selective"] = trips == wanted and opens == contacts
        log["timing_ok"] = all(log["on_s"][key] is not None and abs(log["on_s"][key] - expected) <= .005
                               for key, expected in expected_times.items())
        direct_times = {}
        if point in CUT:
            if variant == "refusal":
                direct_times.update({key: .290 for key in contacts})
            elif failed:
                direct_times.update({key: .090 for key in local - {failed}})
                direct_times.update({key: .340 for key in contacts - (local - {failed})})
            else:
                direct_times.update({key: .090 for key in contacts})
        if point in CUT and variant == "main" and not log["dsl_event_delay_s"]:
            preopen = rows[min(range(len(rows)), key=lambda i: abs(rows[i]["time_s"] - .520))]
            loaded = sorted(key for key in direct_times
                            if 1000 * max(preopen[f"{point}_{key}_{phase}_A"] for phase in "ABC") > 1.)
            unloaded = sorted(set(direct_times) - set(loaded))
            log["carrying_paths_1A"] = loaded
            log["unloaded_paths_1A"] = unloaded
            direct_times = {key: direct_times[key] for key in loaded}
        log["physical_timing_ok"] = all(log["opens_s"][key] is not None and abs(log["opens_s"][key] - expected) <= .005
                                        for key, expected in direct_times.items())
        log["match_actual_phasors"] = all(abs(item["discrepancy_A"]) <= .05 for item in log["pick_comparison"])
        log["fault_isolated"] = point not in CUT or log["end_bus_u1_pu"][point] < .005
        log["qualified"] = (log["switch_selective"] and log["timing_ok"] and log["match_actual_phasors"]
                            and log["fault_isolated"] and log["physical_timing_ok"] and log["end_s"] >= STOP-dt
                            and not log["numerical_warnings"])
        with (result_dir / (name + ".csv")).open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        log["exportable"] = True
        sheet.Release()
    except Exception as exception:
        log.update(error=str(exception), traceback=traceback.format_exc())
    if (result_dir / (name + ".progress.json")).exists() and log.get("qualified"):
        (result_dir / (name + ".progress.json")).unlink()
    print(name, log.get("qualified"), log.get("on_s"), log.get("error"), flush=True)
    bench.ns.write_json(result_dir / (name + ".json"), log)
    return log


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings", type=Path, default=bench.HERE / "measurement_settings.json")
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--dt", type=float, default=.0005)
    parser.add_argument("--group", choices=("surviving", "outage", "s2_brief", "s2_internal"), default="surviving")
    parser.add_argument("--output", default="autonomous")
    parser.add_argument("--export", action="store_true")
    args = parser.parse_args()
    settings = json.loads(args.settings.read_text(encoding="utf-8"))
    both = ("LL", "LG")
    if args.pilot:
        tests = [("S2", "LL", "main", "", 0.)]
    elif args.group == "surviving":
        tests = [("S2", fault, "main", "", 0.) for fault in both]
        tests += [(side, fault, "main", "", 0.) for side in ("L1", "L2") for fault in both]
    elif args.group == "s2_internal":
        tests = [("S2", fault, "main", "", 0.) for fault in both]
    elif args.group == "s2_brief":
        tests = [("S2", fault, "refusal", "", 0.) for fault in both]
        tests += [("S2", fault, "bf", "BC35", 0.) for fault in both]
    else:
        tests = [("S1", fault, scenario, "", 0.) for fault in both for scenario in ("main", "refusal")]
        tests += [("S1", fault, "bf", "C_ESS2", 0.) for fault in both]
    source = {"original_network": bench.WORK / "S2-base/network.json",
              "old_pf_project": bench.OUT / "tr4_full_closure_20261211/step78/S2_native_relays.pfd"}
    before = {key: bench.sha(path) for key, path in source.items()}
    result_dir = bench.HERE / args.output
    result_dir.mkdir(parents=True, exist_ok=True)
    data = []
    copied_projects = []
    with bench.ns.engine(bench.e.PF, bench.RUNTIME, "S2_87B_") as (app, pf, db):
        print("Working database", db, flush=True)
        for test in tests:
            bank, devices, grounding = bench.build(app, pf, "I01_ES2", 1.1, .0001, True)
            if not data:
                bench.ns.write_json(result_dir / "metadata.json", inspect_metadata(bank, devices))
            result = experiment(app, pf, bank, devices, test, settings, result_dir, args.dt)
            data.append(result)
            app.ResetCalculation()
            if result.get("exportable") and args.export:
                events = app.GetFromStudyCase("IntEvt")
                # Generated events are RMS results. Baseline PFD inputs retain only the fault.
                for event in events.GetContents("*.EvtSwitch", 0):
                    event.Delete()
                app.WriteChangesToDb()
            bank.project.Deactivate()
            if result.get("exportable") and args.export:
                bank.project.loc_name = "S2_87B_" + result["name"]
                copied_projects.append(bank.project)
            else:
                bank.project.Delete()
        if copied_projects:
            user = app.GetCurrentUser()
            export = user.CreateObject("ComPfdexport", "S2 autonomous protection")
            export.g_objects = copied_projects
            converted = result_dir / "S2_native_87B_study.pfd"
            export.g_file = str(converted)
            export.exportCurrentState = 1
            export.exportExternalFiles = 1
            assert export.Execute() == 0 and converted.stat().st_size > 0

    after = {key: bench.sha(path) for key, path in source.items()}
    assert before == after
    counts = Counter(str(item.get("qualified")) for item in data)
    bench.ns.write_json(result_dir / "summary.json",
        dict(sources_unchanged=after,
             cases=[{k: v for k, v in r.items() if k not in ("commands", "traceback", "pick_comparison")} for r in data],
             counts=counts))


if __name__ == "__main__":
    main()
