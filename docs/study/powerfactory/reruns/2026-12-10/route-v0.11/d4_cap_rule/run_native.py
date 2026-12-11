"""框架 6.2 的并网电容规则与 S006 的对地电容，在独立 PowerFactory 工作库运行。"""
import argparse
from contextlib import contextmanager
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from study_io import read_csv, write_csv, write_json

TOL = 0.01
TAN = math.tan(math.acos(0.95))
PCC = "GRID_35_MINE"


@contextmanager
def native_context(replay_dir, runtime, package):
    sys.path.insert(0, str(replay_dir))
    import pfd_replay as replay

    source = replay_dir / "run_20261210_142611_932075"
    manifest = replay.load(source / "runs.json")
    db_source = source / "import/workdb"
    db_hashes = manifest["packages"]["import"]["database_sha256"]
    pfd = Path(manifest["archive"])
    assert replay.file_hashes(db_source) == db_hashes
    assert replay.digest(pfd) == manifest["archive_sha256"]
    runtime.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f"d4_{package}_", dir=runtime))
    db = work / "workdb"
    shutil.copytree(db_source, db)
    assert replay.file_hashes(db) == db_hashes
    cfg = replay.load(source / package / "interface.json")
    exports = work / "exports"
    exports.mkdir()
    cfg["paths"].update(workspace=str(db), exports=str(exports))
    path = work / "interface.json"
    replay.save(path, cfg)
    pf_root = Path(manifest["pf"]["pf_root"])
    os.environ["PATH"] = str(pf_root) + os.pathsep + os.environ["PATH"]
    with os.add_dll_directory(str(pf_root)):
        sys.path[:0] = [str(pf_root / "Python/3.10"), str(replay.SCRIPTS)]
        import powerfactory as pf
        from pf_common import Context, Interface

        app = pf.GetApplicationExt(None, None, f'/general.workspacedirectory "{db}"')
        assert app and Path(app.GetWorkspaceDirectory()).resolve() == db.resolve()
        replay.active_project(app, cfg)
        try:
            yield Context(package, Interface(str(path)), app), pf, source, manifest["archive_sha256"]
        finally:
            assert replay.digest(pfd) == manifest["archive_sha256"]
            assert replay.file_hashes(db_source) == db_hashes


def share_q(total, limits):
    remaining = total
    result = {}
    ids = sorted(limits, key=limits.__getitem__)
    for i, name in enumerate(ids):
        result[name] = min(limits[name], remaining/(len(ids)-i))
        remaining -= result[name]
    return result


def annual(ctx, pf, archive, output, limit_hours, source_hash, strict):
    from controlled_state import checked, write
    from pkg3_qds import profiles, setup_grid_controls

    _, rows, mode, _, curves = profiles(ctx)
    rows = rows[:limit_hours]
    state = setup_grid_controls(ctx, mode, rows[0], ctx.cmd("load_flow"), {})
    write(state.ldf, "iopt_asht", 0)
    for ctrl in state.sharing.values():
        write(ctrl, "outserv", 1)
    cap_buses = {r["cap_id"]: r["bus"] for r in state.tables["shunt"]}
    pcc = state.o[PCC]
    source_p_set = ctx.attr("source.p_set_mw")
    source_q_set = ctx.attr("source.q_set_mvar") if "q_set_mvar" in ctx.iface.data.get("attributes",{}).get("source",{}) else "qgini"
    units = {name: state.o[name] for name in state.bess if not state.o[name].outserv}
    ratings = {name: checked(obj, "sgn", "MVA") for name, obj in units.items()}
    for obj in units.values():
        write(obj, "av_mode", "constq")
        write(obj, "q_min", 0.)
    caps = {name: state.o[name] for name in cap_buses if not state.o[name].outserv}
    cap_on = {name: bool(obj.ncapa) for name, obj in caps.items()}
    reverse_threshold = 0.0 if strict else -TOL
    warn_type = pf.OutputWindow.MessageType.Warn
    err_type = pf.OutputWindow.MessageType.Error
    win = ctx.app.GetOutputWindow()
    issues = []
    all_rows = []
    total_calls = 0
    e3 = read_csv(archive / "qcircle/engine/engine_year_circle.csv")
    ref_cols = {f"{name}_e3": name for name in caps}
    for i, row in enumerate(rows):
        call_count = 0

        def solve(step, optional=False):
            nonlocal call_count
            call_count += 1
            win.Clear()
            rc = state.ldf.Execute()
            valid = bool(ctx.app.IsLdfValid())
            errors, warnings = list(win.GetContent(err_type) or []), list(win.GetContent(warn_type) or [])
            if rc != 0 or not valid or errors or warnings:
                issues.append(dict(hour=i, step=step, rc=rc, valid=valid, errors=errors, warnings=warnings))
            if rc != 0 or not valid or errors:
                if optional:
                    return None
                raise RuntimeError(f"Native load flow failed at hour {i}, {step}: {issues[-1]}")
            return checked(pcc, "m:P:bus1", "MW"), checked(pcc, "m:Q:bus1", "Mvar")

        for (name, attr), values in curves.items():
            write(state.o[name], attr, values[i])
        headroom = {}
        for name, obj in units.items():
            p = curves[name, source_p_set][i]
            rating = ratings[name]
            headroom[name] = math.sqrt(max(0., rating**2-p**2))
            write(obj, "q_max", headroom[name]/rating)
            write(obj, source_q_set, 0.)
        p, q = solve("base")
        accepted, rejected = 0, 0
        for _ in range(2*len(caps)+1):
            on = [name for name, value in cap_on.items() if value]
            off = [name for name, value in cap_on.items() if not value]
            on_trial = q > abs(p)*TAN+TOL and bool(off)
            off_trial = q < reverse_threshold and bool(on)
            if not on_trial and not off_trial:
                break
            ordered = sorted(off if on_trial else on,
                             key=lambda n: ((1 if on_trial else -1) * round(
                                 checked(state.o[cap_buses[n]], "m:u", "p.u."), 9), n))
            selected = ordered[0]
            write(caps[selected], "ncapa", int(on_trial))
            trial = solve("cap_"+selected, optional=True)
            if trial is None or (on_trial and trial[1] < reverse_threshold):
                write(caps[selected], "ncapa", int(not on_trial))
                p, q = solve("restore_"+selected)
                rejected += 1
                break
            cap_on[selected] = on_trial
            p, q = trial
            accepted += 1
        q_total = 0.0
        for _ in range(20):
            excess = q - abs(p)*TAN
            if (-1e-6 <= excess <= 1e-6 and q >= 0) or (excess <= 0 and q_total <= 1e-10):
                break
            target = min(max(q_total + excess, 0.0), sum(headroom.values()))
            if q < 0:
                target = min(target, max(0., q_total+q-1e-6))
            if abs(target-q_total) < 1e-9:
                break
            q_total = target
            for name, value in share_q(q_total, headroom).items():
                write(units[name], source_q_set, value)
            p, q = solve("storage_q")
        assert all(bool(obj.ncapa) == cap_on[name] for name, obj in caps.items())
        max_s = 0.0
        for name, obj in units.items():
            s = math.hypot(checked(obj, "m:P:bus1", "MW"), checked(obj, "m:Q:bus1", "Mvar"))
            if s > ratings[name]+1e-4:
                raise ValueError(f"Storage outside capability circle: {name}, {i}, {s}")
            max_s = max(max_s, s)
        total_calls += call_count
        compare = e3[i]
        assert int(compare["hour"]) == i and compare["timestamp"] == row["timestamp"]
        all_rows.append(dict(hour=i, timestamp=row["timestamp"], pcc_p_mw=p, pcc_q_mvar=q,
                             absorption_excess=q > abs(p)*TAN+TOL, reverse_q=q < 0,
                             pcc_power_factor=abs(p)/math.hypot(p, q) if p or q else 1.0,
                             max_bess_s_mva=max_s, cap_actions=accepted, rejected_cap_steps=rejected,
                             native_calls=call_count, final_rc=0, **{n:int(v) for n,v in cap_on.items()},
                             **{column:int(compare[old]) for column, old in ref_cols.items()}))
        if i == 0 or (i+1) % 1000 == 0:
            print(f"Native Y0001 {i+1}/{len(rows)} hours, {total_calls} load flows", flush=True)
    name = "annual" if len(rows) == 8760 else f"annual_probe_{len(rows)}"
    if strict:
        name += "_strict"
    write_csv(output / f"{name}.csv", all_rows)
    changes = lambda col: sum(a[col] != b[col] for a, b in zip(all_rows, all_rows[1:]))
    summary = dict(hours=len(all_rows), reverse_step_threshold_mvar=reverse_threshold, source_pfd_sha256=source_hash, native_calls=total_calls,
                   absorption_hours=sum(r["absorption_excess"] for r in all_rows),
                   reverse_q_hours=sum(r["reverse_q"] for r in all_rows),
                   cap_switching_pf={n:changes(n) for n in caps},
                   cap_switching_e3={n:changes(n+"_e3") for n in caps},
                   different_cap_state_hours={n:sum(r[n] != r[n+"_e3"] for r in all_rows) for n in caps},
                   max_bess_s_mva=max(r["max_bess_s_mva"] for r in all_rows), native_issues=issues)
    write_json(output / f"{name}_verification.json", summary)
    print({k:v for k,v in summary.items() if k != "native_issues"}, flush=True)
    state.close()


def add_ground_shunts(grid,buses,write):
    caps = []
    for bus in buses:
        cap = grid.CreateObject("ElmShnt",bus.loc_name+"_TR4_phase_to_ground")
        cub = bus.CreateObject("StaCubic",cap.loc_name)
        # PowerFactory 2024 technology 2 is the grounded-star 3PH-YN shunt.
        for attr,value in (("bus1",cub),("shtype",2),("ushnm",bus.uknom),("ctech",2),
                           ("cgnd",0),("iintgnd",0),("ncapa",1),("ncapx",1)):
            write(cap,attr,value)
        b_us=2*math.pi*50*2.39
        q_mvar=b_us*bus.uknom**2*1e-6
        for attr,value in (("ccap",2.39),("bcap",b_us),("qtotn",q_mvar),("qcapn",q_mvar)):
            if cap.HasAttribute(attr):
                cap.SetAttribute(attr,value)
            if math.isclose(cap.GetAttribute("ccap"),2.39,abs_tol=1e-4):
                break
        else:
            raise RuntimeError(f"Capacitance readback failed on {bus.loc_name}: {cap.ccap}, {cap.bcap}, {cap.qcapn}")
        write(cap,"B0toB1",1.)
        caps.append(cap)
    return caps

def ground(ctx, pf, prior, output, source_hash):
    from controlled_state import ControlledState, checked, write
    from pkg3_qds import native_settings

    state = ControlledState(ctx)
    mode = next(r for r in ctx.read("modes.csv") if r["mode_id"] == "T4-M21")
    section = next(r for r in ctx.read("sections.csv") if r["section_id"] == "S006")
    state.prepare(mode, section)
    for name in ("PV_A","PV_B","PV_C","PV_D"):
        write(state.o[name], "outserv", 1)
    old = read_csv(prior / "pkg2/exports/pkg2_controls.csv")
    for r in old:
        if (r["mode_id"],r["section_id"],r["event_id"]) != ("T4-M21","S006","NONE") or r["value"] == "NA":
            continue
        write(state.o[r["element_id"]], "nntap" if r["quantity"]=="tap_pos" else "ncapa", int(float(r["value"])))
    buses = [state.o[f"BUS_LOAD_10_{side}"] for side in ("I","II")]
    shc = ctx.cmd("short_circuit")
    for command in [state.ldf, *shc.GetContents("*.ComLdf",1)]:
        write(command, "iopt_at", 0)
        write(command, "iopt_asht", 0)
    common = {**native_settings(ctx,"pkg4")["point_options"], **ctx.opt("short_circuit.method_complete"),
              "ildfinit":1, "iiterMethod":1, "cfac_full":1, "iopt_cur":0, "iopt_shc":"spgf"}
    for key, value in common.items():
        write(shc, key, value)
    caps = add_ground_shunts(state.grid,buses,write)
    win = ctx.app.GetOutputWindow()
    rows, commands = [], []
    for active in (False,True):
        for cap in caps:
            write(cap,"outserv",int(not active))
        for bus in buses:
            assert state.solve(), state.last
            voltage = checked(bus,"m:u","p.u.")
            write(shc,"shcobj",bus)
            win.Clear()
            rc = shc.Execute()
            valid = bool(ctx.app.IsShcValid())
            errors = list(win.GetContent(pf.OutputWindow.MessageType.Error) or [])
            warnings = list(win.GetContent(pf.OutputWindow.MessageType.Warn) or [])
            amps = checked(bus,"m:Ikss","kA")*1000 if rc == 0 and valid and not errors else None
            commands.append(dict(bus=bus.loc_name, ground_cap_enabled=active, rc=rc, valid=valid,
                                 errors=errors,warnings=warnings,output=list(win.GetContent() or [])))
            rows.append(dict(section="S006",mode="T4-M21", bus=bus.loc_name, c_each_phase_uf=2.39 if active else 0,
                             voltage_prefault_pu=voltage, initial_earth_fault_a=amps, native_rc=rc,
                             result_valid=valid, warnings=len(warnings), k4_reference_a=13.13 if active else None,
                             deviation_pct=100*(amps/13.13-1) if active and amps is not None else None))
    write_csv(output/"s006_ground_capacitance.csv", rows)
    write_json(output/"ground_commands.json", dict(source_pfd_sha256=source_hash, commands=commands,
                 shunts=[{k:cap.GetAttribute(k) for k in ("loc_name","ccap","cgnd","iintgnd","qcapn","ushnm")} for cap in caps]))
    print(rows, flush=True)
    state.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job",choices=("annual","ground"))
    parser.add_argument("replay_dir",type=Path)
    parser.add_argument("archive",type=Path)
    parser.add_argument("runtime",type=Path)
    parser.add_argument("--hours",type=int,default=8760)
    parser.add_argument("--strict-reverse",action="store_true")
    parser.add_argument("--output",type=Path,default=HERE)
    args = parser.parse_args()
    if not 1 <= args.hours <= 8760:
        parser.error("--hours must be between 1 and 8760")
    package = "pkg3" if args.job == "annual" else "pkg4"
    with native_context(args.replay_dir.resolve(),args.runtime.resolve(),package) as (ctx,pf,prior,digest):
        if args.job == "annual":
            annual(ctx,pf,args.archive,args.output,args.hours,digest,args.strict_reverse)
        else:
            ground(ctx,pf,prior,args.output,digest)


if __name__ == "__main__":
    main()
