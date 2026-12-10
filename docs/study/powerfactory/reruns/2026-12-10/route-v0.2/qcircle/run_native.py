"""TR4 T4 apparent-power circle study using an isolated copy of the verified PF database."""
import argparse
import math
import os
from pathlib import Path
import shutil
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
REPLAY = ROOT / "outputs/tr4_t4_followup"
OLD = REPLAY / "run_20261210_142611_932075"
sys.path.insert(0, str(REPLAY))
import pfd_replay as replay


def qmax_pu(p, sn):
    return math.sqrt(max(0, 1 - (p/sn)**2))


def circle_limits(state, values):
    from controlled_state import write
    for name, limit in values.items():
        obj = state.o[name]
        assert obj.GetAttributeUnit("q_min") == obj.GetAttributeUnit("q_max") == "p.u."
        write(obj, "q_min", -limit)
        write(obj, "q_max", limit)


def setup_control():
    import controlled_reactive
    original = controlled_reactive.configure
    def configure(state, refs, component, sources, enabled, write):
        original(state, refs, component, sources, enabled, write)
        circle_limits(state, {g:1. for g in state.bess})
    controlled_reactive.configure = configure


def annual(ctx):
    import pkg3_qds
    import qds_channels
    original = pkg3_qds.profiles
    def profiles(ctx):
        ids, rows, mode, epochs, curves = original(ctx)
        for r in ctx.read("build/static_generator.csv"):
            if r["kind"] != "bess":
                continue
            g = r["sgen_id"]
            sn = float(r["sn_mva"])
            p = curves[g,ctx.attr("source.p_set_mw")]
            assert max(map(abs,p)) <= sn + 1e-6
            limits = [qmax_pu(v,sn) for v in p]
            curves[g,"q_max"] = limits
            curves[g,"q_min"] = [-q for q in limits]
        return ids,rows,mode,epochs,curves
    pkg3_qds.profiles = profiles
    qds_channels.native_body(ctx)


def launch(job, folder):
    manifest = replay.load(OLD/"runs.json")
    archive = Path(manifest["archive"])
    source = OLD/"import/workdb"
    database_hash = manifest["packages"]["import"]["database_sha256"]
    assert replay.file_hashes(source) == database_hash
    assert replay.digest(archive) == manifest["archive_sha256"]
    folder.mkdir()
    (folder/"exports").mkdir()
    db = folder/"workdb"
    shutil.copytree(source,db)
    assert replay.file_hashes(db) == database_hash
    pkg = "pkg3" if job=="annual" else "pkg2"
    cfg = replay.load(OLD/pkg/"interface.json")
    cfg["paths"].update(workspace=str(db),exports=str(folder/"exports"))
    replay.save(folder/"interface.json",cfg)
    pfroot = Path(manifest["pf"]["pf_root"])
    assert sys.version_info[:2] == (3,10)
    with os.add_dll_directory(str(pfroot)):
        os.environ["PATH"] = str(pfroot)+os.pathsep+os.environ["PATH"]
        sys.path[:0] = [str(pfroot/"Python/3.10"),str(replay.SCRIPTS)]
        import powerfactory
        from pf_common import Interface,Context,licensed
        app = powerfactory.GetApplicationExt(None,None,f'/general.workspacedirectory "{db}"')
        assert Path(app.GetWorkspaceDirectory()).resolve() == db.resolve()
        replay.active_project(app,cfg)
        iface = Interface(str(folder/"interface.json"))
        assert not licensed(iface,pkg)
        ctx = Context(pkg,iface,app)
        setup_control()
        if job=="annual":
            annual(ctx)
        else:
            from matrix import calculate
            calculate(ctx,OLD,job)
    assert replay.file_hashes(source) == database_hash and replay.digest(archive) == manifest["archive_sha256"]
    replay.save(folder/"acceptance.json",{"source_pfd_sha256":manifest["archive_sha256"],
        "source_import_database_matches_replay":True,"job":job,"exports":replay.file_hashes(folder/"exports")})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job",choices=["annual","matrix"])
    parser.add_argument("folder",type=Path,help="New work folder in this study")
    args=parser.parse_args()
    launch(args.job,HERE / args.folder)
