"""Independently replay the Scheme 2 PFD in an empty PowerFactory database."""

import argparse
import json
from pathlib import Path

from s2_native_rms import HERE, RUNTIME, e, ns, sha


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--folder", default="suite")
    p.add_argument("--cases", nargs="+", default=[
        "S2_LL_main_ok_R0", "S2_LG_refusal_ok_R0", "S2_LL_bf_BC35_R0", "S1_LL_bf_C_ESS2_R0",
        "L2_LG_main_ok_R0"])
    a = p.parse_args()
    folder = HERE / a.folder
    source = folder / "S2_native_87B_study.pfd"
    hashes = {"imported_sha256": sha(source)}
    result = {}
    with ns.engine(e.PF, RUNTIME, "S2_empty_reimport_") as (app, pf, db):
        user = app.GetCurrentUser()
        importer = user.CreateObject("ComPfdimport", "S2 verification input")
        importer.g_target = user
        importer.g_file = str(source)
        importer.activatePrj = 0
        assert importer.Execute() == 0
        projects = {x.loc_name: x for x in user.GetContents("*.IntPrj", 0)}
        for name in a.cases:
            ref = json.loads((folder / (name+".json")).read_text(encoding="utf-8"))
            if not ref.get("exportable") or not ref.get("switch_selective") or ref.get("numerical_warnings"):
                result[name] = dict(status="expected source validation was incomplete")
                continue
            project = projects["S2_87B_" + name]
            assert project.Activate() == 0
            app.ResetCalculation()
            case = app.GetActiveStudyCase()
            events = app.GetFromStudyCase("IntEvt")
            initial = [obj.GetClassName() for obj in events.GetContents("*", 0)]
            assert initial == ["EvtShc"], initial
            log = []
            inc, sim, ldf = (app.GetFromStudyCase(f) for f in ("ComInc", "ComSim", "ComLdf"))
            comp, = project.GetContents("S2_87B_Composite_" + name + ".ElmComp", 1)
            relay, = comp.GetContents("*.ElmDsl", 0)
            monitored = [(relay, "s:"+k, k) for k in ref["on_s"]]
            switches = {obj.loc_name.removeprefix("CB_"): obj for obj in project.GetContents("*.ElmCoup", 1)}
            monitored += [(switches[k], "m:closed", "CB_"+k) for k in ref["opens_s"]]
            sheet = ns.monitor(app, inc, "Isolated replay", monitored)
            ns.execute(app, pf, "ComLdf reimport", ldf.Execute, log)
            ns.execute(app, pf, "ComInc reimport", inc.Execute, log)
            for stop in (.55, .70, .88, 1.2):
                sim.tstop = stop
                ns.execute(app, pf, "ComSim reimport "+str(stop), sim.Execute, log)
            vec = case.CreateObject("IntVec", "S2 replay")
            rows = ns.read_wave(sheet, monitored, vec)
            vec.Delete()
            seen_trip = {k: next((row["time_s"]-.5 for row in rows if row[k] > .5), None) for k in ref["on_s"]}
            seen_open = {k: next((row["time_s"]-.5 for row in rows if row["CB_"+k] < .5), None) for k in ref["opens_s"]}
            def deltas(left, right):
                return {k: (v-right[k]) if v is not None and right[k] is not None else None for k,v in left.items()}
            def same(left, right):
                return all((v is None and right[k] is None) or
                    (v is not None and right[k] is not None and abs(v-right[k]) <= inc.dtgrd*1.01)
                    for k,v in left.items())
            result[name] = dict(trip_samples_s=seen_trip, opened_contacts_s=seen_open,
                trip_time_delta_s=deltas(seen_trip,ref["on_s"]), contact_time_delta_s=deltas(seen_open,ref["opens_s"]),
                exact_agreement=same(seen_trip,ref["on_s"]) and same(seen_open,ref["opens_s"]),
                first_inputs=initial, last_time_s=rows[-1]["time_s"], commands=log)
            print(name, result[name]["exact_agreement"], flush=True)
            project.Deactivate()
    assert sha(source) == hashes["imported_sha256"]
    ns.write_json(folder / "pfd_reimport.json", dict(**hashes, cases=result))
    assert all(item.get("exact_agreement", True) for item in result.values())


if __name__ == "__main__":
    main()
