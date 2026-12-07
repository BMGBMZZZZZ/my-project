"""``python -m perunit_study e1|e2``: run a stage and write its outputs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import config as config_module
from . import e1, e2
from .inputs import TOPOLOGIES


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m perunit_study", description=__doc__)
    parser.add_argument("--config", type=Path, default=None, help="configuration file (default: the packaged criteria.json)")
    sub = parser.add_subparsers(dest="stage", required=True)
    p1 = sub.add_parser("e1", help="recompute the published TR4 sections and compare with pandapower")
    p1.add_argument("--cases", type=Path, required=True, help="checkout of the cases repository, unpacked")
    p1.add_argument("--out", type=Path, required=True, help="report file (JSON)")
    p2 = sub.add_parser("e2", help="survival matrices of the four topologies")
    p2.add_argument("--cases", type=Path, required=True, help="checkout of the cases repository")
    p2.add_argument("--sections", type=Path, required=True, help="checkout of the typical-operation-section repository")
    p2.add_argument("--out", type=Path, required=True, help="output directory")
    p2.add_argument("--topologies", nargs="+", default=list(TOPOLOGIES), choices=TOPOLOGIES)
    p2.add_argument("--only-sections", nargs="+", default=None, help="section IDs, for a partial run")
    p2.add_argument("--processes", type=int, default=1)
    args = parser.parse_args(argv)
    cfg = config_module.load(args.config)

    if args.stage == "e1":
        report = {**e1.recompute(args.cases, cfg), **e1.manifest(args.cases, config_module.snapshot(cfg))}
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        for name, n in report["networks"].items():
            print(f"{name}: {n['sections_compared']} sections, max |dVm| {n['max_abs_dvm_pu']:.3e} p.u., max |dVa| {n['max_abs_dva_degree']:.3e} deg, vs published {n['max_abs_dvm_pu_vs_published']:.3e} p.u.")
        if report["refused"]:
            print("perunit refused:", file=sys.stderr)
            for message in sorted({r["message"] for r in report["refused"]}):
                print("  " + message, file=sys.stderr)
        return 0 if report["passed"] else 1

    summary = e2.run(args.cases, args.sections, args.out, config=cfg, topologies=args.topologies, sections=args.only_sections, processes=args.processes)
    for name, s in summary["topologies"].items():
        print(f"{name}: {s['scenarios']} scenarios x {s['modes']} modes, {s['cells']} cells, {s['cells_passed']} pass ({100 * s['cell_pass_rate']:.1f}%), {s['scenarios_covered']} scenarios covered, grounding fails {s['cells_failing_grounding']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
