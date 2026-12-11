"""Reimport the corrected B1 PFD into a fresh database and replay its native RMS."""

import argparse
import math
import os
from pathlib import Path
import sys
import tempfile

from run_b1_rms import EXPORT_CASE, FAULT_OFF, FAULT_ON, HERE, PARAMS, monitored_channels, run_command
from run_b1_rms import results, write_json
from study_io import read_csv


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pf_root", type=Path)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("--archive", type=Path, default=HERE)
    args = parser.parse_args()
    root, archive = args.pf_root.resolve(), args.archive.resolve()
    database = Path(tempfile.mkdtemp(prefix="b1_pfd_readback_", dir=args.runtime.resolve()))
    os.environ["PATH"] = str(root) + os.pathsep + os.environ["PATH"]
    proof = {"workspace": str(database), "native_commands": []}
    with os.add_dll_directory(str(root)):
        sys.path.insert(0, str(root / "Python/3.10"))
        import powerfactory as pf

        app = pf.GetApplicationExt(None, None, f'/general.workspacedirectory "{database}"')
        assert app and Path(app.GetWorkspaceDirectory()).resolve() == database
        user = app.GetCurrentUser()
        command = user.CreateObject("ComPfdimport", "TR4_B1_readback")
        command.g_file = str(archive / "TR4_B1_H2_Tp10ms.pfd")
        command.g_target = user
        command.activatePrj = 0
        commands = proof["native_commands"]
        run_command(app, pf, commands, "ComPfdimport", command.Execute)
        project, = user.GetContents(f"TR4_B1_{EXPORT_CASE}.IntPrj", 0)
        assert app.ActivateProject(project.loc_name) == 0
        proof["project"] = project.loc_name
        converter, = app.GetCalcRelevantObjects("*.ElmGenstat")
        terminal = converter.bus1.GetParent()
        composite, = app.GetCalcRelevantObjects("*.ElmComp")
        controller, = [
            element for element in composite.pelm
            if element and element.GetClassName() == "ElmDsl" and element.typ_id
            and element.typ_id.loc_name == "TR4_REGFM_Control"
        ]
        params = dict(zip(PARAMS.split(","), controller.params))
        assert params["H"] == 2.0 and math.isclose(params["Tp"], 0.010, rel_tol=1e-6)
        proof["controller_parameters"] = params
        ldf, inc, sim = (app.GetFromStudyCase(kind) for kind in ("ComLdf", "ComInc", "ComSim"))
        events = sorted((event.time, event.i_shc, event.p_target.loc_name)
                        for event in inc.p_event.GetContents("*.EvtShc", 0))
        assert events == [(FAULT_ON, 0, terminal.loc_name), (FAULT_OFF, 4, terminal.loc_name)]
        assert (inc.iopt_sim, inc.iopt_net) == ("rms", "sym")
        assert math.isclose(inc.dtgrd, 0.001, rel_tol=1e-6) and sim.tstop == 10.0
        proof["fault_events"] = events
        run_command(app, pf, commands, "ComLdf", ldf.Execute)
        run_command(app, pf, commands, "ComInc", inc.Execute)
        run_command(app, pf, commands, "ComSim", sim.Execute)
        channels = monitored_channels(terminal, converter, controller)
        rows = results(inc.p_resvar, channels, "B1", EXPORT_CASE)
        project.Deactivate()
    expected = read_csv(archive / f"{EXPORT_CASE}.csv")
    assert len(rows) == len(expected)
    proof["matched_rows"] = len(rows)
    differences = {
        column: max(abs(float(saved[column]) - replayed[column]) for saved, replayed in zip(expected, rows))
        for column in ["time_s"] + [label for _, _, label in channels]
    }
    assert max(differences.values()) < 1e-5, differences
    proof["max_abs_sample_difference_by_channel"] = differences
    write_json(archive / "pfd_readback.json", proof)
    print(f"Reimported and replayed {len(rows)} native RMS samples", flush=True)


if __name__ == "__main__":
    main()
