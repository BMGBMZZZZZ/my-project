"""Use cloned native relay templates for source-limit and asymmetry controls."""
from argparse import ArgumentParser
import hashlib
import math
from pathlib import Path
import sys
import traceback


HERE = Path(__file__).resolve().parent
S7 = HERE.parents[1] / "tr4_s7_relay_20261211"
sys.path.insert(0, str(S7))
import study
from s7base import begin, e, fresh, ns

OUT = HERE / "s7_native_extension"
PHASE_TYPES = {"3ph": 0, "2ph": 1, "1phg": 2, "2phg": 3}
CASES = (
    ("X1", "3ph", 1.5, ""),
    ("F2", "3ph", 1.5, "LF2"),
    ("X1", "3ph", 1.1, ""),
    ("F2", "3ph", 1.1, "LF2"),
    ("X1", "2ph", 1.1, ""),
    ("F2", "2ph", 1.1, ""),
    ("F2", "1phg", 1.1, ""),
    ("F2", "2phg", 1.1, ""),
    ("F2", "2phg", 1.1, "LF2"),
)
ON = .5
STOP = 1.4
STEP = .001


def signal_trace(st, relays, disabled, asym):
    channels = e.channels(st, asym)
    for tag, (relay, oc, devices) in relays.items():
        channels.append((st[-1][tag], "m:closed", f"{tag}_closed"))
        if tag == disabled:
            continue
        channels.extend(((relay, "s:yout", f"{tag}_trip"), (oc, "s:y_s", f"{tag}_pickup")))
        if "U< (I>)" in devices:
            channels.append((devices["U< (I>)"], "s:yout", f"{tag}_uv"))
        if "VI angle directional" in devices:
            channels.extend((devices["VI angle directional"], f"s:{sense}_A", f"{tag}_dir_{sense}")
                            for sense in ("fwd", "rev"))
    return channels


def report(log, rows, relays, asym):
    post = [r for r in rows if r["time_s"] >= ON]
    log["end_s"] = rows[-1]["time_s"]
    log["observed_pickup_s"] = {x:next((r["time_s"]-ON for r in post if r.get(x+"_pickup",0)>.5),None) for x in relays}
    log["observed_trip_s"] = {x:next((r["time_s"]-ON for r in post if r.get(x+"_trip",0)>.5),None) for x in relays}
    log["observed_open_s"] = {x:next((r["time_s"]-ON for r in post if r.get(x+"_closed",1)<.5),None) for x in relays}
    log["observed_uv_s"] = {x:next((r["time_s"]-ON for r in post if r.get(x+"_uv",0)>.5),None) for x in relays}
    log["observed_dir_s"] = {sense:next((r["time_s"]-ON for r in post if r.get(f"BC10_dir_{sense}",0)>.5),None)
                             for sense in ("fwd", "rev")}
    log["peak_bus_model_pu"] = max(r[f"{k}_voltage_pu"] for r in rows for k in ("L1","L2","F1","F2","X1","X2"))
    if asym:
        log["peak_of_three_phase_bus_pu"] = max(r[f"{k}_{p}_u"] for r in rows
                                                for k in ("L1","L2","F1","F2","X1","X2") for p in "ABC")
        log["phase_current_ka_60ms"] = {k:[next((r[f"{k}_{p}_i"] for r in post if r["time_s"]>=.56),None)
                                           for p in "ABC"] for k in (*relays, "ESS2")}
    if asym and log.get("end_s", 0.) > .50:
        loc = log["location"]
        sample = next((r for r in post if r["time_s"] > .505), None)
        if sample:
            volts = [sample[f"{loc}_{p}_u"] for p in "ABC"]
            log["fault_phase_u_at_505ms_pu"] = volts
            expected = {"2ph": 0, "1phg": 1, "2phg": 2}[log["phase"]]
            log["verified_grounded_phase_count"] = sum(v < .005 for v in volts)
            assert log["verified_grounded_phase_count"] == expected, (log["phase"], volts)
    log["numerical_warnings"] = sum(int(c["warning_count"]) for c in log["commands"]
                                    if any("不收敛" in m or "not converg" in m.lower() for m in c["warnings"]))
    log["quality"] = (
        "不足" if log.get("halt") or log["end_s"] < STOP-STEP
        or log["numerical_warnings"] or log["peak_bus_model_pu"] >= 1.3
        or log.get("peak_of_three_phase_bus_pu", 0.) > 2.0 else "有效"
    )


def run(app, pf, st, relay_objects, location, phase, limit, disabled):
    asym = phase != "3ph"
    name = f"{location}_{phase}_{int(limit*10)}_{disabled or 'all'}"
    log = dict(case=name, location=location, phase=phase, limit_In=limit, disabled=disabled,
               fault_s=ON, step_s=STEP, stop_s=STOP, commands=[], quality="不足")
    try:
        app.ResetCalculation()
        _, b, _, _, _, vfd, devices, breakers = st
        mode = "A1" if location == "F2" else "B1"
        log["mode"] = mode
        log["demand"] = e.adjust(st, 1.0, 3 if mode == "A1" else 1, 2, .6, .5, False)
        for tag, breaker in breakers.items():
            breaker.on_off = 1
            relay_objects[tag][0].outserv = int(tag == disabled)
        ev = app.GetFromStudyCase("IntEvt")
        ns.reset_events(ev)
        fault = ns.fault(ev, location+"_fault", b[location], ON, PHASE_TYPES[phase])
        fault.R_f = 0.0
        for index in (1, 2):
            event = ev.CreateObject("EvtLod", f"VFD{index}")
            event.time, event.p_target, event.dP, event.dQ = .5075, vfd[index], -100., -100.
        assert not ev.GetContents("*.EvtSwitch", 1)
        log["fault_readback"] = dict(type_code=fault.i_shc, target=fault.p_target.loc_name,
                                    phases=str(fault.GetAttribute("i_pspg")) if fault.HasAttribute("i_pspg") else None)
        ns.execute(app, pf, "ComLdf", app.GetFromStudyCase("ComLdf").Execute, log["commands"])
        log["controller"] = {}
        for tag, device in devices.items():
            params = ns.parameter_set(device, mode, limit=limit)
            params[6] = .025
            device[2].params = params
            assert all(math.isclose(x, y, abs_tol=1e-7, rel_tol=2e-7) for x, y in zip(params, device[2].params))
            log["controller"][tag] = dict(zip(ns.PARAMS.split(","), device[2].params))
        inc, sim = (app.GetFromStudyCase(k) for k in ("ComInc", "ComSim"))
        network = "unsym" if asym else "sym"
        inc.iopt_sim, inc.iopt_net, inc.tstart, inc.iopt_adapt, inc.dtgrd = "rms", network, 0., 0, STEP
        inc.p_event = ev
        for key in ("itrlx", "itrmx", "itrmxint"):
            inc.SetAttribute(key, max(inc.GetAttribute(key), 40))
        ch = signal_trace(st, relay_objects, disabled, asym)
        sheet = ns.monitor(app, inc, "New_test_" + name, ch)
        ns.execute(app, pf, "ComInc", inc.Execute, log["commands"])
        for end in ((.535, .78, 1.2, STOP) if asym else (STOP,)):
            sim.tstop = end
            ns.execute(app, pf, "ComSim", sim.Execute, log["commands"])
            log["commands"][-1]["until_s"] = end
            cmd = log["commands"][-1]
            if cmd["warning_count"] > 80 and any("不收敛" in w or "not converg" in w.lower() for w in cmd["warnings"]):
                log["halt"] = "excessive iteration warnings"
                break
        log["generated_switches"] = [{"t":x.time, "target":x.p_target.loc_name} for x in ev.GetContents("*.EvtSwitch", 1)]
        vec = app.GetActiveStudyCase().CreateObject("IntVec", "Supplementary_S7_trace")
        rows = ns.read_wave(sheet, ch, vec)
        vec.Delete()
        report(log, rows, relay_objects, asym)
        study.write_trace(OUT / f"{name}.csv", rows)
    except Exception as exc:
        log.update(error=str(exc), traceback=traceback.format_exc())
    finally:
        print(name, log["quality"], log.get("observed_open_s"), log.get("error",""), flush=True)
        ns.write_json(OUT / f"{name}.json", log)
    return log


def main():
    global OUT, STEP
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--fine", action="store_true")
    args = parser.parse_args()
    selected = CASES
    if args.fine:
        OUT = HERE / "s7_native_fine"
        STEP = .0005
        selected = tuple(CASES[i] for i in (0, 1, 4, 3, 5))
    OUT.mkdir(parents=True, exist_ok=True)
    source = e.D7 / "S7_motor_cases.pfd"
    sha = hashlib.sha256(source.read_bytes()).hexdigest()
    with begin() as (app, pf, _):
        st, _ = fresh(app, pf)
        rels = study.build(app, st)
        cases = []
        for args in selected:
            data = run(app, pf, st, rels, *args)
            cases.append(data)
            ns.write_json(OUT/"summary.json", dict(source_pfd_sha256=sha, cases=cases))
            if len(cases) <= 2:
                found = data.get("observed_open_s",{}).get("FX1" if len(cases)==1 else "BC10")
                expected = .2695 if len(cases)==1 else .6797
                assert data["quality"] == "有效" and found is not None and abs(found-expected)< .001
        st[0].Deactivate()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == sha
    ns.write_json(OUT/"summary.json", dict(source_pfd_sha256=sha, source_unchanged=True, cases=cases))


if __name__ == "__main__":
    main()
