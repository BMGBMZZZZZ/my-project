"""Run the frozen TR4 Step 5 launchers with their writable files on local C:."""

import argparse
import msvcrt
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile


OUTPUTS = Path(__file__).resolve().parents[1]
LAUNCHERS = {
    "B": ("tr4_pf_recovery_20261212", "pf_start.py", "runs", 2),
    "B52": ("tr4_finish_20261212", "shift_start.py", "shift_runs", 3),
}


def stage_launcher(scenario, staging):
    source_dir, filename, output_dir, output_sites = LAUNCHERS[scenario]
    source_dir = OUTPUTS / source_dir
    source = (source_dir / filename).read_text(encoding="utf-8-sig")
    source_anchor = "HERE=Path(__file__).resolve().parent"
    output_anchor = f"HERE/'{output_dir}'"
    if source.count(source_anchor) != 1 or source.count(output_anchor) != output_sites:
        raise RuntimeError(f"Unexpected launcher layout: {source_dir / filename}")

    staged = staging / filename
    source = source.replace(source_anchor, f"HERE=Path({str(source_dir)!r})\nOUTPUT=Path(__file__).resolve().parent")
    source = source.replace(output_anchor, f"OUTPUT/'{output_dir}'")
    staged.write_text(source, encoding="utf-8")
    return staged


def run(options, local_temp):
    staging = Path(tempfile.mkdtemp(prefix="TR4_native_", dir=local_temp))
    launcher = stage_launcher(options.scenario, staging)
    args = [sys.executable, "-I", "-B", str(launcher), options.mode]
    if options.scenario == "B52":
        args.extend(["--buffer", "52"])
    env = dict(os.environ, POWERSHELL_TELEMETRY_OPTOUT="1", DOTNET_CLI_TELEMETRY_OPTOUT="1")
    print(f"Local staging: {launcher.parent}", flush=True)
    return subprocess.run(args, env=env, check=False).returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=LAUNCHERS)
    parser.add_argument("mode", choices=("check", "probe", "pilot", "all"))
    opts = parser.parse_args()
    if sys.version_info[:2] != (3, 10) or struct.calcsize("P") != 8:
        parser.error("Use 64-bit Python 3.10, for example py -3.10")

    local_temp = (Path(os.environ["LOCALAPPDATA"]) / "Temp").resolve()
    if local_temp.drive.upper() != "C:":
        parser.error(f"Expected a local C: staging volume, got {local_temp}")
    if opts.mode == "check":
        return run(opts, local_temp)
    with (local_temp / "TR4_step5_PF.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise SystemExit(f"Another TR4 Step 5 run holds the local lock ({exc})") from exc
        return run(opts, local_temp)


if __name__ == "__main__":
    sys.exit(main())
