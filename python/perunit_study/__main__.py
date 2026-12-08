"""``python -m perunit_study e1|e2|e3|e4|sc-factor``: run a stage and write its outputs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import config as config_module
from . import e1, e2, e3, e4, sc_factor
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
    p3 = sub.add_parser("e3", help="survival matrices with controls, and the Ik max scan")
    for p in (p3,):
        p.add_argument("--cases", type=Path, required=True, help="checkout of the cases repository")
        p.add_argument("--sections", type=Path, required=True, help="checkout of the typical-operation-section repository")
        p.add_argument("--out", type=Path, required=True, help="output directory")
        p.add_argument("--topologies", nargs="+", default=list(TOPOLOGIES), choices=TOPOLOGIES)
        p.add_argument("--only-sections", nargs="+", default=None, help="section IDs, for a partial run")
        p.add_argument("--processes", type=int, default=1)
    p4 = sub.add_parser("e4", help="minimum mode cover, ranking, criteria table, motor starting")
    p4.add_argument("--e3", type=Path, required=True, help="output directory of the e3 stage")
    p4.add_argument("--cases", type=Path, required=True, help="checkout of the cases repository")
    p4.add_argument("--sections", type=Path, required=True, help="checkout of the typical-operation-section repository")
    p4.add_argument("--out", type=Path, required=True, help="output directory")
    p4.add_argument("--topologies", nargs="+", default=list(TOPOLOGIES), choices=TOPOLOGIES)
    p5 = sub.add_parser("sc-factor", help="sensitivity: the ranking against the converter contribution to Ik max")
    p5.add_argument("--e3", type=Path, required=True, help="output directory of the e3 stage, cells.csv included")
    p5.add_argument("--cases", type=Path, required=True, help="checkout of the cases repository")
    p5.add_argument("--sections", type=Path, required=True, help="checkout of the typical-operation-section repository")
    p5.add_argument("--out", type=Path, required=True, help="output directory")
    p5.add_argument("--topologies", nargs="+", default=list(TOPOLOGIES), choices=TOPOLOGIES)
    args = parser.parse_args(argv)
    cfg = config_module.load(args.config)

    if args.stage == "sc-factor":
        summary = sc_factor.run(args.e3, args.cases, args.sections, args.out, config=cfg, topologies=args.topologies)
        for name, item in summary["by_factor"].items():
            sets = ", ".join(f"{t} {s['mode_count']} modes, {s['scenarios_covered']} covered" for t, s in item["topologies"].items())
            print(f"factor {item['factor']:g}: {item['order_and_levels']} ({sets})")
        return 0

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

    if args.stage == "e4":
        summary = e4.run(args.e3, args.cases, args.sections, args.out, config=cfg, topologies=args.topologies)
        for row in summary["ranking"]:
            t = summary["topologies"][row["topology"]]
            print(f"{row['rank']}. {row['topology']}: bus-fault coverage {100 * row['coverage_bus_fault']:.1f}%, other {100 * row['coverage_other']:.1f}%, "
                  f"{row['mode_count']} modes ({', '.join(m['mode'] for m in t['modes'])}), {row['switch_count']} switches, exposure {row['weighted_exposure_h']:.0f} h")
        return 0

    if args.stage == "e3":
        summary = e3.run(args.cases, args.sections, args.out, config=cfg, topologies=args.topologies, sections=args.only_sections, processes=args.processes)
        for name, s in summary["topologies"].items():
            effect = s["control_effect"]
            print(f"{name}: {s['cells']} cells, {s['cells_passed']} pass; scenarios covered {effect['scenarios_covered_baseline']} without controls, "
                  f"{effect['scenarios_covered_with_controls_without_added_criteria']} with controls, {effect['scenarios_covered_with_controls']} with short circuit, peak current, capacitor step and power factor; "
                  f"Ik max cases failing {s['short_circuit_scan']['failing']} of {s['short_circuit_scan']['cases']}")
        return 0

    summary = e2.run(args.cases, args.sections, args.out, config=cfg, topologies=args.topologies, sections=args.only_sections, processes=args.processes)
    for name, s in summary["topologies"].items():
        print(f"{name}: {s['scenarios']} scenarios x {s['modes']} modes, {s['cells']} cells, {s['cells_passed']} pass ({100 * s['cell_pass_rate']:.1f}%), {s['scenarios_covered']} scenarios covered, grounding fails {s['cells_failing_grounding']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
