"""Test a dedicated critical-board feed from the existing T4 diesel model."""

import csv
import math
import os
from pathlib import Path
import sys
import tempfile
from time import monotonic


HERE = Path(__file__).resolve().parent
OUTPUTS = HERE.parents[1]
sys.path.insert(0, str(OUTPUTS / "tr4_m22_m23_live_20261212"))
from recheck import (  # noqa: E402
    AllModes, BUS, CONTACTS, HAND, LOADS, LOCATION, PF, SIDES, SOURCE, Transfer, candidate, engine,
    inputs, live, load_readback, occupied, power, require, save, sha, table, use_dispatch, value,
)


CANDIDATE_LENGTH_KM = 2.
CABLE_SCREEN_A = 700.
SOURCE_ID = "GEN_A"
LOCKED_CASES = (
    ("one_far_motor_3In", ("II",), 3.),
    ("one_far_motor_6In", ("II",), 6.),
    ("both_motors_6In", ("I", "II"), 6.),
)


def install(board):
    bank = board.state
    diesel = bank.o[SOURCE_ID]
    terminal = board.term("Review_Diesel_Independent_Terminal")
    diesel.bus1 = terminal.CreateObject("StaCubic", SOURCE_ID + "_Dedicated")
    feeder = board.coupler("Review_Dedicated_Diesel_Feed", terminal, board.board["I"])
    locked = {}
    for side in SIDES:
        load = bank.grid.CreateObject("ElmLod", "Review_Locked_Motor_" + side)
        load.bus1 = board.board[side].CreateObject("StaCubic", load.loc_name)
        load.outserv = 1
        locked[side] = load
    return diesel, feeder, locked


def configure(bank, board, diesel, feeder, locked, mode):
    bank.app.ResetCalculation()
    bank.prepare(mode, "S003", "complete")
    for name in CONTACTS:
        (bank.breakers.get(name) or bank.o[name]).on_off = 0
    for side in SIDES:
        board.normal[side].on_off = 0
        board.tie[side].on_off = 1
        for name in LOADS[side]:
            bank.o[name].outserv = 0
        locked[side].outserv = 1
    for name in ("SW_GEN_A", "SW_GEN_B"):
        bank.o[name].on_off = 0
    feeder.on_off = 1
    diesel.outserv = 0
    diesel.ip_ctrl = 1
    diesel.av_mode = "constv"
    diesel.usetp = 1.
    diesel.pgini = 10.89


def solve(bank, pf):
    win = bank.app.GetOutputWindow()
    win.Clear()
    code = bank.state.ldf.Execute()
    return dict(rc=code, valid=bool(bank.app.IsLdfValid()),
                warnings=list(win.GetContent(pf.OutputWindow.MessageType.Warn) or []),
                errors=list(win.GetContent(pf.OutputWindow.MessageType.Error) or []))


def readback(bank, board, diesel, feeder, ratings, result):
    if result["rc"] or not result["valid"] or result["errors"]:
        return result
    p, q = power(diesel)
    source_s = math.hypot(p, q)
    ends = {side: {quantity: value(board.cable, f"m:{quantity}:{side}") for quantity in ("P", "Q", "I")}
            for side in ("bus1", "bus2")}
    line_current = 1e3 * max(abs(x["I"]) for x in ends.values())
    line_loss_mw = math.fsum(x["P"] for x in ends.values())
    line_mvar = math.fsum(x["Q"] for x in ends.values())
    source_current = value(diesel, "m:I:bus1")
    result.update(
        source_p_mw=p, source_q_mvar=q, source_s_mva=source_s,
        source_pct_sn=100 * source_s / ratings["sn_mva"],
        source_pct_pmax=100 * p / ratings["p_max_mw"],
        source_i_a=abs(source_current) * 1e3 if source_current is not None else None,
        voltage_pu={s: value(board.board[s], "m:u") if live(board.board[s]) else None for s in SIDES},
        cable_ends=ends, cable_current_a=line_current, cable_active_loss_kw=1e3 * line_loss_mw,
        cable_net_q_kvar=1e3 * line_mvar, cable_pct_screen=100 * line_current / CABLE_SCREEN_A,
        original_main_energized={s: live(bank.o[BUS[s]]) for s in SIDES},
        fault_terminal_energized=live(bank.target(LOCATION)),
        contacts_open={n: not (bank.breakers.get(n) or bank.o[n]).on_off for n in CONTACTS},
        originals_open={s: not bank.o[s].on_off for s in ("SW_GEN_A", "SW_GEN_B")},
        board_normal_open={s: not board.normal[s].on_off for s in SIDES},
        independent_feeder_closed=bool(feeder.on_off), other_diesel_out=bool(bank.o["GEN_B"].outserv),
        loads=load_readback(bank),
    )
    result["upstream_isolated"] = (
        all(result["contacts_open"].values()) and all(result["originals_open"].values())
        and all(result["board_normal_open"].values()) and result["independent_feeder_closed"]
        and result["other_diesel_out"] and not any(result["original_main_energized"].values())
        and not result["fault_terminal_energized"]
    )
    return result


def locked_rotor(bank, pf, board, diesel, feeder, locked, ratings, base, sides, multiple):
    nominal = {}
    for s in sides:
        motor = bank.state.rows["motor"]["MOTOR_" + s]
        k = float(motor["s_rated_mva"]) * multiple
        pfactor = float(motor["start_cos_phi"])
        nominal[s] = (k * pfactor, k * math.sqrt(1 - pfactor**2))
        bank.o["MOTOR_" + s].outserv = 1
        locked[s].outserv = 0

    bank.state.ldf.iopt_at = 0
    bank.state.ldf.iopt_asht = 0
    estimated = base.copy()
    for iteration in range(1, 41):
        for s, (p, q) in nominal.items():
            locked[s].plini = p * estimated[s]**2
            locked[s].qlini = q * estimated[s]**2
        result = solve(bank, pf)
        if result["rc"] or not result["valid"] or result["errors"]:
            return {**result, "converged": False, "iterations": iteration, "locked_motor_rated_pq": nominal}
        volts = {s: value(board.board[s], "m:u") for s in SIDES}
        if max(abs(volts[s] - estimated[s]) for s in sides) < 1e-6:
            result = readback(bank, board, diesel, feeder, ratings, result)
            result.update(converged=True, iterations=iteration, locked_motor_rated_pq=nominal,
                          locked_motor_actual_pq={s: power(locked[s]) for s in sides},
                          dip_pct=100 * max(1 - volts[s] / base[s] for s in SIDES))
            return result
        estimated = {s: (estimated[s] + volts[s]) / 2 for s in SIDES}
    return {**result, "converged": False, "iterations": 40, "locked_motor_rated_pq": nominal}


def write_summary(path, details):
    fieldnames = ("mode", "case", "rc", "valid", "converged", "iterations", "source_p_mw", "source_q_mvar",
                  "source_s_mva", "source_pct_sn", "source_pct_pmax", "source_i_a", "board_I_pu", "board_II_pu",
                  "dip_pct", "cable_current_a", "cable_pct_screen", "cable_active_loss_kw", "cable_net_q_kvar",
                  "upstream_isolated", "warnings", "errors")
    with path.open("w", newline="", encoding="utf-8-sig") as fd:
        writer = csv.DictWriter(fd, fieldnames=fieldnames)
        writer.writeheader()
        for mode, cases in details.items():
            for name, result in cases.items():
                row = {k: result.get(k) for k in fieldnames if k in result}
                row.update(mode=mode, case=name, warnings=len(result["warnings"]), errors=len(result["errors"]))
                for side in SIDES:
                    row[f"board_{side}_pu"] = result.get("voltage_pu", {}).get(side)
                writer.writerow(row)


def run(out):
    require(not occupied(), "PowerFactory is already occupied")
    bess = inputs()["B52"]
    generator_input = HAND / "build/synchronous_machine.csv"
    motor_input = HAND / "build/motor.csv"
    original = {str(p): sha(p) for p in (SOURCE, generator_input, motor_input)}
    generator, = (r for r in table(generator_input) if r["gen_id"] == SOURCE_ID)
    require(generator["parallel_operation"] == "forbidden", "Check the diesel parallel-operation premise")
    ratings = {k: float(generator[k]) for k in ("sn_mva", "p_max_mw", "vn_kv")}
    workspace = Path(tempfile.mkdtemp(prefix="TR4_M22_Diesel_DB_")).resolve()
    started = monotonic()
    details = {}
    os.environ["PATH"] = str(PF) + os.pathsep + os.environ["PATH"]
    os.environ["POWERFACTORY_HOME"] = str(PF)
    with os.add_dll_directory(str(PF)):
        print("GetApplicationExt", workspace, flush=True)
        app, pf = engine(workspace)
        require(pf.__version__ == "24.0.2" and not app.GetActiveProject()
                and not app.GetCurrentUser().GetContents("*.IntPrj", 1), "Expected empty PF 24.0.2 workspace")
        save(out / "connection.json", dict(engine=pf.__version__, workspace=str(workspace),
                                          seconds=monotonic() - started))
        bank = AllModes(app)
        use_dispatch(bank, bank.sections["S003"], bess)
        board = Transfer(bank.state)
        board.cable.dline = CANDIDATE_LENGTH_KM
        ideal = bank.grid.CreateObject("ElmXnet", "Review_Independent_Reference")
        ideal.bus1 = board.board["I"].CreateObject("StaCubic", ideal.loc_name)
        ideal.bustp = "SL"
        ideal.usetp = 1.
        control = {mode: candidate(bank, pf, board, ideal, mode) for mode in ("M22", "M23")}
        save(out / "ideal_control.json", control)
        for mode, result in control.items():
            prior = result["cases"]["ideal_independent_source"]
            require(all(result["checks"].values()) and abs(prior["source_mva"] - 12.7251318) < 1e-4,
                    f"Previous ideal-source benchmark did not reproduce for {mode}")
        ideal.outserv = 1
        ideal.Delete()
        diesel, feeder, locked = install(board)
        for mode in ("M22", "M23"):
            cases = details[mode] = {}
            configure(bank, board, diesel, feeder, locked, mode)
            steady = cases["running"] = readback(bank, board, diesel, feeder, ratings, solve(bank, pf))
            require(steady.get("upstream_isolated") and all(v is not None for v in steady["voltage_pu"].values()),
                    f"Dedicated diesel connection or load flow was not verified for {mode}: {steady}")
            print(mode, "running", steady["source_s_mva"], steady["cable_current_a"], steady["voltage_pu"], flush=True)
            for label, sides, multiple in LOCKED_CASES:
                configure(bank, board, diesel, feeder, locked, mode)
                # Establish the pre-start control state before freezing tap and capacitor changes.
                initial = solve(bank, pf)
                require(initial["rc"] == 0 and initial["valid"], f"Cannot establish pre-start state for {mode} {label}")
                read = cases[label] = locked_rotor(bank, pf, board, diesel, feeder, locked, ratings,
                                                   steady["voltage_pu"], sides, multiple)
                print(mode, label, read["converged"], read.get("source_s_mva"), read.get("cable_current_a"), flush=True)
            save(out / "native_readback.json", details)
        app.ResetCalculation()
        bank.project.Deactivate()

    require(all(sha(Path(p)) == digest for p, digest in original.items()), "Frozen input changed")
    write_summary(out / "native_summary.csv", details)
    save(out / "inputs.json", dict(source=SOURCE_ID, ratings=ratings, generator_input=generator,
                                  frozen_sha256=original, tie_proxy=dict(length_km=CANDIDATE_LENGTH_KM,
                                  research_ampere_screen=CABLE_SCREEN_A), lock_rotor_cases=LOCKED_CASES,
                                  B52_bess_mw=bess))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    out = Path(tempfile.mkdtemp(prefix="run_", dir=HERE))
    print("Results:", out, flush=True)
    run(out)
