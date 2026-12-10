"""Re-run package 4 and grid-connected transformer transfer studies from the verified PFD import."""
import argparse
import csv
import datetime as dt
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
PREV = HERE.parents[1] / "tr4_t4_followup"
BASE = PREV / "run_20261210_142611_932075"
sys.path.insert(0, str(PREV))
import pfd_replay as replay

TIE = "SW_TIE_LOAD_10"
SIDES = ("I", "II")


def apply_interlock(switches, out):
    """Isolate a failed feed before transfer. Block the tie if both incomers would close."""
    after = switches.copy()
    if after[TIE]:
        for side in SIDES:
            tr = "TR_MAIN_" + side
            if tr in out or not after["SW_" + tr + "_HV"] or "BUS_LOAD_35_" + side in out:
                after["SW_" + tr + "_LV"] = 0
        if all(after["SW_TR_MAIN_" + side + "_LV"] for side in SIDES):
            after[TIE] = 0
    return after


def short_circuit(ctx):
    import pkg4_short_circuit as sc
    original = sc.switch_state

    def with_interlock(*args):
        switches, out = original(*args)
        return apply_interlock(switches, out), out

    sc.switch_state = with_interlock
    try:
        sc.body(ctx)
    finally:
        sc.switch_state = original


def ats(ctx):
    from controlled_state import ControlledState, checked
    from motor_start_controlled import Adjustments, freeze
    from motor_start_interface import FIELD

    state = ControlledState(ctx)
    modes = {m["mode_id"]: m for m in ctx.read("modes.csv")}
    rows = []
    for section in ctx.read("sections.csv"):
        if section["state"] != "G":
            continue
        for before, after in (("T4-M19", "T4-M22"), ("T4-M20", "T4-M23")):
            state.prepare(modes[before], section)
            if not state.solve():
                raise ValueError(("prefault", before, section["section_id"], state.last))
            prefault = state.snapshot()
            for side in SIDES:
                motor = "MOTOR_" + side
                if float(section[motor + "_p_mw"]) >= 0:
                    continue
                bay = "TR_MAIN_" + side
                bus = "BUS_LOAD_10_" + side
                spec = state.rows["motor"][motor]
                gen = "LOAD_" + side + "_GENERAL"
                load = state.o[gen]
                shunt = "CAP_LOAD_" + side
                evt = "OUT_" + bay
                changes = Adjustments()
                try:
                    state.prepare(modes[after], section, evt)
                    switches = apply_interlock(state.flags["switches"], state.flags["outaged"])
                    for k in (TIE, "SW_TR_MAIN_I_LV", "SW_TR_MAIN_II_LV"):
                        changes.set(state.o[k], FIELD["switch_closed"], int(switches[k]))
                    assert switches[TIE] and not switches["SW_" + bay + "_LV"]
                    assert not any(state.flags["enabled"][g] for g in ("GEN_A", "GEN_B"))
                    freeze(state, prefault, changes)
                    changes.set(state.o[motor], FIELD["out_of_service"], 1)
                    pl = ctx.attr("load.p_mw")
                    ql = ctx.attr("load.q_mvar")
                    base_p, base_q = (load.GetAttribute(f) for f in (pl, ql))
                    s0 = float(spec["s_rated_mva"]) * float(spec["lrc_pu"])
                    vn, pf = float(spec["vn_kv"]), float(spec["start_cos_phi"])
                    voltage = prefault["bus"][bus]
                    for iteration in range(1, 40):
                        locked_mva = s0 * voltage**2
                        changes.set(load, pl, base_p + locked_mva * pf)
                        changes.set(load, ql, base_q + locked_mva * math.sqrt(1-pf**2))
                        if not state.solve():
                            raise ValueError(("locked rotor", after, section["section_id"], side, state.last))
                        actual_v = checked(state.o[bus], FIELD["measured_voltage"], "p.u.")
                        error = abs(actual_v - voltage)
                        if error < 2e-7:
                            break
                        voltage = actual_v
                    else:
                        raise ValueError(("locked rotor iteration", before, section["section_id"], side))
                    data = state.snapshot()
                    # Only loads, one shunt, and the study motor are on the transferred section.
                    important = "LOAD_" + side + "_IMPORTANT"
                    other_p = -float(section[important + "_p_mw"])
                    other_q = other_p * float(state.rows["load"][important]["q_rated_mvar"]) / float(state.rows["load"][important]["p_rated_mw"])
                    cap_q = float(state.rows["shunt"][shunt]["q_rated_mvar"]) * data["shunts"][shunt] * actual_v**2
                    tie_p, tie_q = base_p + other_p + locked_mva * pf, base_q + other_q + locked_mva * math.sqrt(1-pf**2) - cap_q
                    tie_i = math.hypot(tie_p, tie_q) / (math.sqrt(3) * vn * actual_v)
                    switch = state.o[TIE]
                    measured_i = None
                    # If the native switch has a current result, cross-check its unit and magnitude.
                    for channel in ("m:I:bus1", "m:I:bus2"):
                        if switch.HasAttribute(channel) and switch.GetAttributeUnit(channel) == "kA":
                            measured_i = checked(switch, channel, "kA")
                            if abs(tie_i - measured_i) > 0.0002:
                                raise ValueError(("switch current consistency",tie_i, measured_i))
                            break
                    rows.append(dict(section=section["section_id"], prefault_mode=before, transfer_mode=after,
                        outage=bay, receiving_section=side, motor=motor, motor_prefault_MW=-float(section[motor+"_p_mw"]),
                        tap_I_pre=prefault["taps"]["TR_MAIN_I"], tap_II_pre=prefault["taps"]["TR_MAIN_II"],
                        I_shunt_pre=prefault["shunts"]["CAP_LOAD_I"], II_shunt_pre=prefault["shunts"]["CAP_LOAD_II"],
                        receiving_vm_pre_pu=prefault["bus"][bus], receiving_vm_locked_pu=actual_v,
                        healthy_transformer_loading_pct=data["branch"]["TR_MAIN_" + ("II" if side=="I" else "I")],
                        locked_motor_ka=s0*actual_v/(math.sqrt(3)*vn), tie_MW=tie_p, tie_Mvar=tie_q, tie_ka=tie_i,
                        native_switch_ka=measured_i, fixed_point_iterations=iteration, voltage_residual_pu=error))
                finally:
                    changes.restore()
                    state.close()
    out = Path(ctx.exports) / "ats_locked_rotor.csv"
    with out.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def body(ctx):
    # replay.work has selected the package licence according to the worker.
    (short_circuit if ctx.package == "pkg4" else ats)(ctx)


def launch(which):
    status = replay.load(BASE/"runs.json")
    env = status["pf"]
    if Path(env["executable"]).resolve() != Path(sys.executable).resolve():
        raise ValueError("Use the verified PowerFactory Python 3.10")
    source = BASE / "import/workdb"
    archive = Path(status["archive"])
    expected = status["packages"]["import"]["database_sha256"]
    if replay.file_hashes(source) != expected or replay.digest(archive) != status["archive_sha256"]:
        raise ValueError("Source archive or database identity differs")
    if not replay.is_clear(replay.snapshot()):
        raise SystemExit("PowerFactory is occupied")
    folder = HERE / (which + "_" + dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    exports = folder / "exports"
    exports.mkdir(parents=True)
    workspace = folder/"workdb"
    shutil.copytree(source, workspace)
    pkg = "pkg4" if which == "short_circuit" else "pkg2"
    cfg = replay.load(BASE/pkg/"interface.json")
    cfg["paths"].update(workspace=str(workspace), exports=str(exports))
    replay.save(folder/"interface.json", cfg)
    print(folder, flush=True)
    cmd = [sys.executable, "-B", str(Path(__file__)), "--worker", which, str(folder/"interface.json"), env["pf_root"], str(archive)]
    with (folder/"worker.log").open("wb") as stream:
        run = subprocess.run(cmd, stdout=stream, stderr=subprocess.STDOUT, env={**os.environ,"PYTHONIOENCODING":"utf-8"})
    source_intact = replay.file_hashes(source) == expected and replay.digest(archive) == status["archive_sha256"]
    manifest = dict(worker=which, return_code=run.returncode, source_intact=source_intact, seat_released=replay.is_clear(replay.snapshot()),
        archive_sha256=status["archive_sha256"], runner_sha256=replay.digest(Path(__file__)), inputs_from=BASE.name,
        outputs_sha256=replay.file_hashes(exports))
    replay.save(folder/"execution.json", manifest)
    if run.returncode or not source_intact or not manifest["seat_released"]:
        raise SystemExit(run.returncode or 1)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        which, path, root, archive = sys.argv[2:]
        pkg = "pkg4" if which == "short_circuit" else "pkg2"
        # Inject a local module into the prior, audited PFD import runner.
        import types
        worker = types.ModuleType("route_interlock_worker")
        worker.body = short_circuit if which == "short_circuit" else ats
        sys.modules[worker.__name__] = worker
        replay.MODULES[pkg] = worker.__name__
        replay.work(pkg, Path(path), root, Path(archive))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("study", choices=("short_circuit","ats"))
        launch(parser.parse_args().study)
