"""Replay the T4 S003 station-line failure and test isolated critical-board supply."""

import argparse
import json
import math
import os
from pathlib import Path
import sys
import tempfile
from time import monotonic


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUTPUTS = ROOT / "outputs"
sys.path[:0] = [str(OUTPUTS / path) for path in (
    "tr4_final_validation_20261211/t4_protection",
    "tr4_remaining_20261211/t4_transfer",
    "tr4_finish_20261212",
)]

from native_traces import (  # noqa: E402
    AllModes, PF, SOURCE, engine, make_events, prepare, preshort, setup, sha, snap, t0,
)
from scan import BESS, HAND, table, value  # noqa: E402
from shift_start import occupied  # noqa: E402
from transfer import BUS, LOADS, SIDES, Transfer, live, power  # noqa: E402


SCHEDULE = OUTPUTS / "tr4_finish_20261212/05_B52逐时调度.csv"
FROZEN_PFD = "ea67f4a2588096d494061e5941ead5b247b4709b61f8628c4fe2b70c5321f2c4"
FROZEN_B52 = "119c5989459f41a37eba4ac6a384f9bebbbf3ec0a8e2a373f1dfe6ef68b6a769"
LOCATION = "II_0.50"
BLOCKED = "CB_ST35_II_LOAD"
CONTACTS = ("CB_ST35_II_NEW", "SW_TIE_LOAD_35", "SW_TR_MAIN_II_HV")
HISTORICAL_KA = {"M22": 19.56360268334069, "M23": 18.073254164554903}


def require(ok, detail):
    if not ok:
        raise RuntimeError(detail)


def save(path, data):
    with path.open("w", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def inputs():
    require(sha(SOURCE) == FROZEN_PFD, "Frozen PFD digest mismatch")
    require(sha(SCHEDULE) == FROZEN_B52, "B52 schedule digest mismatch")
    section, = (row for row in table(HAND / "sections.csv") if row["section_id"] == "S003")
    require((section["group"], section["hour"], section["state"]) == ("Y0001", "354", "G"),
            "S003 handover must point to the Y0001 H0354 grid-connected extreme")
    row, = (row for row in table(SCHEDULE) if (row["year"], row["hour"]) == (section["group"], section["hour"]))
    bess = float(row["bess_MW"])
    require(math.isclose(bess, 2.181, abs_tol=1e-6), "Unexpected S003 active power")
    return {"original": None, "B52": bess}


def use_dispatch(bank, original, bess_mw):
    row = dict(original)
    if bess_mw is not None:
        for name in BESS:
            row[f"{name}_p_mw"] = str(bess_mw / len(BESS))
    bank.sections["S003"] = row


def load_readback(bank):
    records = {}
    for side in SIDES:
        for name in (*LOADS[side], f"LOAD_{side}_GENERAL"):
            obj = bank.o[name]
            energized = live(obj)
            records[name] = dict(
                energized=energized,
                demand_mw=-float(bank.sections["S003"][f"{name}_p_mw"]),
                actual_mw=value(obj, "m:P:bus1") if energized else 0.,
            )
    return records


def existing(bank, pf, config, trace, events, mode, dispatch):
    prefault_valid = prepare(bank, mode)
    prefault = dict(
        event=bank.state.last["event"],
        references=bank.state.last["references"],
        first_transformer_out=bool(bank.o["TR_MAIN_I"].outserv),
        first_transformer_lv_open=not bank.o["SW_TR_MAIN_I_LV"].on_off,
        main_10kv_tie_closed=bool(bank.o["SW_TIE_LOAD_10"].on_off),
        bess_setpoints_mw={name: value(bank.o[name], "pgini") for name in BESS},
        bess_output_mw={name: value(bank.o[name], "m:P:bus1") for name in BESS} if prefault_valid else {},
    )
    fault = preshort(bank, pf, config, trace, events, mode, LOCATION, (1, 1, 1), block=BLOCKED)
    initial_s = t0(fault, config["87_II_LOAD"])
    opposite = snap(bank, pf, mode, LOCATION, CONTACTS[:1])
    tie_open = snap(bank, pf, mode, LOCATION, CONTACTS[:2])
    isolated = snap(bank, pf, mode, LOCATION, CONTACTS)
    loads = load_readback(bank)
    tie_closed = bool(bank.o["SW_TIE_LOAD_10"].on_off)
    lost_mw = sum(x["demand_mw"] for x in loads.values() if not x["energized"])
    critical_lost_mw = sum(x["demand_mw"] for n, x in loads.items()
                           if not n.endswith("_GENERAL") and not x["energized"])
    expected_bess = .99 if dispatch == "original" else 2.181
    measured_bess = tuple(prefault["bess_output_mw"].values())

    checks = dict(
        prefault_correct=prefault_valid and prefault["event"] == "OUT_TR_MAIN_I"
        and prefault["first_transformer_out"] and prefault["first_transformer_lv_open"]
        and prefault["main_10kv_tie_closed"],
        prefault_bess_matches=all(mw is not None for mw in measured_bess)
        and math.isclose(sum(measured_bess), expected_bess, abs_tol=.002),
        trace_valid=fault["code"] == 0 and fault["prefault_valid"] and not fault["begin"]["errors"]
        and not fault["step_errors"] and not fault.get("remaining_step")
        and all(step["rc"] == 0 for step in fault["steps"]),
        blocked_load_end=fault.get("blocked") == [BLOCKED, 1] and BLOCKED not in fault["open_readbacks"],
        new_end_opens=math.isclose(fault["open_readbacks"].get(CONTACTS[0], -1), .115, abs_tol=1e-5),
        opposite_end_only_keeps_fault_supplied=opposite["fault_terminal_energized"]
        and (opposite["remaining_fault_ka"] or 0.) > 0.,
        additional_bus_tie_open_still_has_motor_path=set(tie_open["graph_sources"]) == {"MOTOR_I", "MOTOR_II"},
        final_isolates_fault=not isolated["fault_terminal_energized"] and not isolated["graph_sources"],
        final_drops_both_sections=not any(isolated["healthy_10kv"].values()) and tie_closed,
        terminal_load_lost_matches=math.isclose(lost_mw, 23.49, abs_tol=1e-5)
        and math.isclose(critical_lost_mw, 10.89, abs_tol=1e-5),
    )
    if dispatch == "original":
        checks["historical_fault_current_matches"] = math.isclose(opposite["remaining_fault_ka"] or 0.,
                                                                   HISTORICAL_KA[mode], abs_tol=.001)
    return dict(mode=mode, dispatch=dispatch, section="S003", year="Y0001", hour=354,
                prefault_load_flow=prefault, native_short_circuit_trace=fault, initial_trip_s=initial_s,
                external_isolation_budget_s=initial_s + .25 + .06 if initial_s is not None else None,
                opposite_end_only=opposite, with_35kv_tie_open=tie_open, final_isolation=isolated,
                existing_10kv_tie_closed=tie_closed, loads=loads, lost_mw=lost_mw,
                critical_lost_mw=critical_lost_mw, checks=checks)


def candidate(bank, pf, boards, source, mode):
    """Test a steady-state boundary using a 1.0 p.u. ideal independent source."""
    app = bank.app
    app.ResetCalculation()
    bank.prepare(mode, "S003", "complete")
    source.outserv = 1
    for name in CONTACTS:
        (bank.breakers.get(name) or bank.o[name]).on_off = 0
    for side in SIDES:
        boards.normal[side].on_off = 0
        boards.tie[side].on_off = 1
        for name in LOADS[side]:
            bank.o[name].outserv = 0

    fault_terminal = bank.target(LOCATION)
    win = app.GetOutputWindow()
    cases = {}
    for label in ("passive_tie_only", "ideal_independent_source"):
        app.ResetCalculation()
        source.outserv = int(label == "passive_tie_only")
        win.Clear()
        code = bank.state.ldf.Execute()
        flags = {side: live(boards.board[side]) for side in SIDES}
        loads = load_readback(bank)
        source_pq = power(source) if live(source) else None
        cases[label] = dict(
            return_code=code, valid=bool(app.IsLdfValid()),
            main_sections_live={side: live(bank.o[BUS[side]]) for side in SIDES},
            board_live=flags,
            board_voltage_pu={s: value(boards.board[s], "m:u") if flags[s] else None for s in SIDES},
            normal_incomers_open=all(not boards.normal[s].on_off for s in SIDES),
            isolation_contacts_open=all(not (bank.breakers.get(n) or bank.o[n]).on_off for n in CONTACTS),
            fault_terminal_live=live(fault_terminal), loads=loads, source_pq=source_pq,
            source_mva=math.hypot(*source_pq) if source_pq is not None else None,
            warnings=list(win.GetContent(pf.OutputWindow.MessageType.Warn) or []),
            errors=list(win.GetContent(pf.OutputWindow.MessageType.Error) or []),
        )
    passive = cases["passive_tie_only"]
    supplied = cases["ideal_independent_source"]
    critical = [r for name, r in supplied["loads"].items() if not name.endswith("_GENERAL")]
    checks = dict(
        both_solves_valid=all(r["return_code"] == 0 and r["valid"] and not r["errors"] for r in cases.values()),
        passive_boards_dead=not any(passive["board_live"].values()),
        upstream_fault_stays_isolated=all(r["normal_incomers_open"] and r["isolation_contacts_open"]
                                          and not r["fault_terminal_live"]
                                          and not any(r["main_sections_live"].values()) for r in cases.values()),
        critical_served=all(r["energized"] and r["actual_mw"] is not None
                            and abs(r["actual_mw"] - r["demand_mw"]) < .01 for r in critical),
        general_remains_unserved=all(not r["energized"] for n, r in supplied["loads"].items()
                                      if n.endswith("_GENERAL")),
    )
    return dict(mode=mode, dispatch="B52", method="ComLdf static supply-path comparison",
                source_model="1.0 pu ideal ElmXnet on critical board I", candidate_cable_km=boards.cable.dline,
                cases=cases, checks=checks)


def run(path, dispatches, topology_only):
    # The target directory is new for every run. The engine's DB is on the local temp volume.
    require(not occupied(), "PowerFactory is already occupied")
    start = monotonic()
    workspace = Path(tempfile.mkdtemp(prefix="TR4_M22_M23_DB_")).resolve()
    os.environ["PATH"] = str(PF) + os.pathsep + os.environ["PATH"]
    os.environ["POWERFACTORY_HOME"] = str(PF)
    with os.add_dll_directory(str(PF)):
        print(f"GetApplicationExt {workspace}", flush=True)
        app, pf = engine(workspace)
        require(pf.__version__ == "24.0.2" and not app.GetActiveProject()
                and not app.GetCurrentUser().GetContents("*.IntPrj", 1), "Expected a new PF 24.0.2 library")
        save(path / "connection.json", dict(engine=pf.__version__, workspace=str(workspace), seconds=monotonic()-start))
        bank = AllModes(app)
        config = setup(bank)
        trace, events = make_events(bank)
        original = dict(bank.sections["S003"])
        results = dict(existing=[], candidate=[], scope=dict(
            relay_trace="Native ComShctrace for 3-phase short circuit with the load-end switch blocked",
            isolation="Native static short-circuit and load-flow readbacks with prescribed contact positions",
            recovery="Native steady-state load flow with an ideal reference, with no RMS transitions or load restart",
        ))
        for dispatch, bess in dispatches.items():
            use_dispatch(bank, original, bess)
            for mode in HISTORICAL_KA:
                result = existing(bank, pf, config, trace, events, mode, dispatch)
                results["existing"].append(result)
                print(mode, dispatch, result["checks"], flush=True)
                save(path / "results.json", results)
        if not topology_only:
            require("B52" in dispatches, "B52 is required for the independent-source candidate")
            use_dispatch(bank, original, dispatches["B52"])
            boards = Transfer(bank.state)
            boards.cable.dline = 2.
            source = bank.grid.CreateObject("ElmXnet", "Review_Independent_Ideal_Supply")
            source.bus1 = boards.board["I"].CreateObject("StaCubic", source.loc_name)
            source.bustp = "SL"
            source.usetp = 1.
            for mode in HISTORICAL_KA:
                result = candidate(bank, pf, boards, source, mode)
                results["candidate"].append(result)
                print(mode, "independent supply", result["checks"], flush=True)
                save(path / "results.json", results)
        app.ResetCalculation()
        bank.project.Deactivate()
    require(inputs() == dispatches, "Frozen inputs changed during the run")
    checks = [r["checks"] for r in results["existing"] + results["candidate"]]
    save(path / "completed.json", dict(case_count=len(checks), checks_passed=all(all(c.values()) for c in checks),
                                        frozen_pfd_sha256=FROZEN_PFD, schedule_sha256=FROZEN_B52))
    return 0 if all(all(c.values()) for c in checks) else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="start a native PowerFactory engine")
    parser.add_argument("--topology-only", action="store_true", help="skip the independent-source candidate")
    args = parser.parse_args()
    dispatches = inputs()
    if not args.run:
        print("Frozen inputs checked. No PF engine started.", dispatches)
        return 0
    path = Path(tempfile.mkdtemp(prefix="run_", dir=HERE)).resolve()
    print("Results:", path, flush=True)
    return run(path, dispatches, args.topology_only)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
