"""``pf-handover``, ``pf-selfcheck``, ``pf-compare``: the PowerFactory handover from the command line."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .common import HANDOVER, NOT_RUN_IN_PF, RESULTS


def add_parsers(sub: Any) -> None:
    h = sub.add_parser("pf-handover", help="TR4 T4 handover package for PowerFactory 2024: generate, self-check, write only if every check passes")
    h.add_argument("--cases", type=Path, required=True, help="checkout of the cases repository, unpacked")
    h.add_argument("--sections", type=Path, required=True, help="checkout of the typical-operation-section repository")
    h.add_argument("--results", type=Path, default=RESULTS, help="formal results (default: docs/study/results)")
    h.add_argument("--out", type=Path, default=HANDOVER, help="output directory (default: docs/study/results/pf_handover/T4)")
    h.add_argument("--processes", type=int, default=1)
    c = sub.add_parser("pf-selfcheck", help="the five checks of part 4 on a written handover package; exit 1 if one fails")
    c.add_argument("--handover", type=Path, default=HANDOVER)
    c.add_argument("--cases", type=Path, required=True)
    c.add_argument("--sections", type=Path, required=True)
    c.add_argument("--results", type=Path, default=RESULTS)
    c.add_argument("--report", type=Path, default=None, help="also write the report (Markdown) here")
    p = sub.add_parser("pf-compare", help="PowerFactory exports beside the engine's results: side-by-side tables, no tolerances, no verdicts")
    p.add_argument("--handover", type=Path, default=HANDOVER)
    p.add_argument("--results", type=Path, default=RESULTS)
    p.add_argument("--exports", type=Path, required=True, help="directory with the CSV files the PowerFactory scripts wrote")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--interface", type=Path, default=Path("docs/study/powerfactory/scripts/pf_interface.json"), help="column names of the exports")


def run(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from . import common, handover, selfcheck

    if args.stage == "pf-compare":
        from . import compare

        summary = compare.run(args.handover, args.results, args.exports, args.out, args.interface)
        for name, item in summary["tables"].items():
            print(f"{name}: {item['rows']} rows ({item['status']})")
        print(f"PowerFactory side: {NOT_RUN_IN_PF}")
        return 0
    inp = common.load(args.cases, args.sections, args.results, cfg)
    if args.stage == "pf-handover":
        texts, _ = handover.generate(inp, processes=args.processes)
    else:
        texts = handover.read(args.handover)
    checks = selfcheck.run(texts, inp)
    md, js = selfcheck.report(checks, handover._sha(texts["manifest.json"]))
    for ch in checks:
        print(f"{'PASS' if ch.passed else 'FAIL'} {ch.name}: {len(ch.findings)} findings {json.dumps(ch.stats, ensure_ascii=False)}")
        for f in ch.findings[:20]:
            print(f"    {f}", file=sys.stderr)
    passed = all(ch.passed for ch in checks)
    if args.stage == "pf-handover":
        if not passed:
            print("self-check failed: nothing written", file=sys.stderr)
            return 1
        handover.write(texts, args.out)
        (args.out / "SELFCHECK.md").write_text(md, encoding="utf-8")
        (args.out / "SELFCHECK.json").write_text(js, encoding="utf-8")
        print(f"written: {args.out} ({len(texts)} files)")
    elif args.report:
        args.report.write_text(md, encoding="utf-8")
    return 0 if passed else 1
