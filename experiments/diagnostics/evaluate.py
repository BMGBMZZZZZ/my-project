"""Three tools on the same broken networks: what each one tells the user.

  runpp                  what pandapower says when the power flow is run
  pandapower.diagnostic  pandapower's own diagnostic function
  pudiag                 the prototype in this directory

Usage:  python evaluate.py run [--quick]   run everything, write results/results.json
        python evaluate.py report          write results/summary.md from results.json
        python evaluate.py sweep           faults of varying size, write results/sweep.md
        python evaluate.py samples         write side-by-side reports for a few cases

Both diagnostic tools are scored at the same three levels against the ground
truth of a fault: *exact* (the row that was changed), *adjacent* (its bus, the
branches at that bus, the section it cut off) and *class* (the right table or
the right kind of problem, no row). For pandapower.diagnostic only entries
that are not in its output for the healthy network count.
"""

from __future__ import annotations

import copy
import io
import json
import logging
import multiprocessing
import platform
import re
import signal
import statistics
import sys
import time
import warnings
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
TIMEOUT = 600

ALIASES = {
    "line": {"line", "lines"}, "trafo": {"trafo", "trafos"}, "trafo3w": {"trafo3w", "trafos3w"},
    "load": {"load", "loads"}, "sgen": {"sgen", "sgens"}, "gen": {"gen", "gens"}, "bus": {"bus", "buses"},
    "ext_grid": {"ext_grid", "ext_grids"}, "switch": {"switch", "switches"},
}
ALL_ALIASES = {alias: table for table, names in ALIASES.items() for alias in names}
#: Checks of pandapower.diagnostic whose result is a bare True: the table they speak about.
CHECK_TABLES = {"no_ext_grid": ["ext_grid"], "wrong_line_capacitance": ["line"]}
#: Keys that name a kind of element without being its table name.
KEY_TABLES = {"generation": ["gen", "sgen"]}
#: Codes of pudiag that describe a symptom, not a cause.
SYMPTOMS = ("PU0400", "PU0401", "PU0403", "PU0404", "PU0405", "PU0501")

#: Healthy networks nobody looked at while the rules were first written (group B).
HELD_OUT = [
    "case4gs", "case5", "case6ww", "case11_iwamoto", "case24_ieee_rts", "case33bw", "case_illinois200",
    "case1888rte", "case2848rte", "case3120sp", "case6470rte", "case6495rte", "case6515rte", "GBnetwork",
    "GBreducednetwork", "iceland", "create_cigre_network_hv", "create_cigre_network_lv", "example_simple",
    "four_loads_with_branches_out", "simple_mv_open_ring_net", "panda_four_load_branch",
    "kb_extrem_landnetz_freileitung", "kb_extrem_landnetz_kabel", "kb_extrem_vorstadtnetz_1",
    "create_kerber_landnetz_freileitung_1", "create_kerber_vorstadtnetz_kabel_1", "create_kerber_dorfnetz",
    "create_synthetic_voltage_control_lv_network", "lv_schutterwald",
]
#: Healthy networks used while the rules were first written (group A).
CALIBRATION = [
    "case9", "case14", "case30", "case118", "case300", "case1354pegase", "mv_oberrhein", "example_multivoltage",
    "create_cigre_network_mv", "case_ieee30", "case39", "case57", "case89pegase", "case2869pegase",
    # Seen in a smoke run of this script, so no longer held out. case145 led to a
    # correction (negative vk_percent is how pandapower writes an equivalent).
    "case145", "create_dickert_lv_network", "simple_four_bus_system",
]
#: Seeds of the random faults: 0 to 2 smoke runs, 100 to 102 first run (results/run1),
#: 200 to 202 second run (results/run2), 300 to 302 this one.
FIRST_DRAW = {False: 300, True: 0}


class _Timeout(BaseException):
    """Not an Exception, so that no tool under test can swallow it."""


def _alarm(_signum, _frame):
    raise _Timeout


def _timed(function):
    """(result, seconds); the result is {"outcome": "timeout" | "crashed", ...} if it comes to that."""
    signal.signal(signal.SIGALRM, _alarm)
    signal.alarm(TIMEOUT)
    start = time.perf_counter()
    try:
        result = function()
    except _Timeout:
        result = {"outcome": "timeout"}
    except Exception as err:  # noqa: BLE001 - a crash of the tool is a result
        result = {"outcome": "crashed", "exception": type(err).__name__, "message": str(err)[:300]}
    finally:
        signal.alarm(0)
    result["seconds"] = round(time.perf_counter() - start, 3)
    return result


def neighbourhood(net: Any, info: dict[str, Any]) -> set[tuple[str, int]]:
    """Elements next to the ground truth: naming one of them puts the reader in the right place."""
    near = {(table, int(index)) for table, index in info.get("near", [])}
    for table, index, _ in info["location"]:
        try:
            if index is None:
                continue
            if table in ("load", "sgen", "gen", "ext_grid", "shunt", "storage"):
                near.add(("bus", int(net[table].bus.at[index])))
            elif table == "line":
                near |= {("bus", int(net.line.from_bus.at[index])), ("bus", int(net.line.to_bus.at[index]))}
            elif table == "trafo":
                near |= {("bus", int(net.trafo.hv_bus.at[index])), ("bus", int(net.trafo.lv_bus.at[index]))}
            elif table == "bus":
                near |= {("line", int(i)) for i in net.line.index[(net.line.from_bus == index) | (net.line.to_bus == index)]}
                near |= {("trafo", int(i)) for i in net.trafo.index[(net.trafo.hv_bus == index) | (net.trafo.lv_bus == index)]}
            elif table == "switch":
                switch = net.switch.loc[index]
                near.add(("bus", int(switch.bus)))
                if switch.et == "b":
                    near.add(("bus", int(switch.element)))
                elif switch.et == "l":
                    near |= {("line", int(switch.element)), ("bus", int(net.line.from_bus.at[switch.element])),
                             ("bus", int(net.line.to_bus.at[switch.element]))}
        except (KeyError, ValueError, TypeError):
            continue  # a fault that points nowhere has no neighbourhood
    return near - {(table, index) for table, index, _ in info["location"]}


# ---------------------------------------------------------------- pandapower.runpp
def judge_runpp(net: Any, info: dict[str, Any]) -> dict[str, Any]:
    import pandapower as pp

    def run():
        trial = copy.deepcopy(net)
        try:
            pp.runpp(trial, **info["options"])
        except Exception as err:  # noqa: BLE001
            message = " ".join(str(err).split())
            names = any(index is not None and re.search(rf"(?<![\d.]){index}(?![\d.])", message)
                        and any(alias in message.lower() for alias in ALIASES.get(table, {table}))
                        for table, index, _ in info["location"])
            return {"outcome": "raises", "exception": type(err).__name__, "message": message[:300], "names_element": bool(names)}
        vm = trial.res_bus.vm_pu[trial.bus.in_service.astype(bool)]
        finite = vm.dropna()
        odd = bool(len(finite) and (finite.min() < 0.8 or finite.max() > 1.2))
        return {"outcome": "returns", "nan_buses": int(vm.isna().sum()),
                "vm_min": float(finite.min()) if len(finite) else None, "vm_max": float(finite.max()) if len(finite) else None,
                "implausible": odd}
    return _timed(run)


# ---------------------------------------------------------------- pandapower.diagnostic
def _table_of(key: Any) -> list[str]:
    if not isinstance(key, str):
        return []
    if key in ALL_ALIASES:
        return [ALL_ALIASES[key]]
    if key in KEY_TABLES:
        return KEY_TABLES[key]
    head = key.split("_")[0]  # "buses_with_gens_and_ext_grids" speaks about buses
    return [ALL_ALIASES[head]] if head in ALL_ALIASES else []


def _entries(result: dict[str, Any]) -> set[tuple[str, str, int | None, str | None]]:
    """What a result of pandapower.diagnostic names: (check, table, row,
    parameter), with row None where it speaks about a table as a whole and
    parameter None where it names none."""
    import numpy as np
    entries: set[tuple[str, str, int | None, str | None]] = set()

    def is_index(value: Any) -> bool:
        return isinstance(value, (int, np.integer)) and not isinstance(value, bool)

    def walk(obj: Any, tables: list[str], check: str) -> None:
        if isinstance(obj, dict):
            for key, value in obj.items():
                named = _table_of(key)
                if named:
                    if value is True or (not isinstance(value, bool) and value is not None and value != [] and value != {}):
                        entries.update((check, table, None, None) for table in named)
                    walk(value, named, check)
                elif is_index(key) and tables:
                    # rows given as keys; what is below describes the row and holds no further rows
                    detail = value.get("param") if isinstance(value, dict) else None
                    entries.update((check, table, int(key), detail if isinstance(detail, str) else None) for table in tables)
                else:
                    walk(value, tables, check)
        elif isinstance(obj, tuple):
            # (row, column, value, restriction): only the first member is a row
            if obj and is_index(obj[0]):
                detail = obj[1] if len(obj) > 1 and isinstance(obj[1], str) else None
                entries.update((check, table, int(obj[0]), detail) for table in tables)
        elif isinstance(obj, (list, set)):
            for value in obj:
                walk(value, tables, check)
        elif is_index(obj):
            entries.update((check, table, int(obj), None) for table in tables)

    for check, value in result.items():
        check = str(check)
        if value is True:
            entries.update((check, table, None, None) for table in CHECK_TABLES.get(check, []))
        walk(value, [], check)
    return entries


_BASELINES: dict[str, set] = {}


def _baseline(name: str) -> set:
    """What pandapower.diagnostic names on the healthy network a fault was put into."""
    if name not in _BASELINES:
        import pandapower as pp
        import pandapower.networks as pn
        import faults
        net = faults.NETWORKS[name]() if name in faults.NETWORKS else getattr(pn, name)()
        _BASELINES[name] = _entries(pp.diagnostic(net, report_style=None, warnings_only=True, return_result_dict=True) or {})
    return _BASELINES[name]


def judge_pp_diagnostic(net: Any, info: dict[str, Any], near: set[tuple[str, int]]) -> dict[str, Any]:
    import pandapower as pp
    if info["options"]:
        # The fault is in an option of runpp, which the diagnostic function is not given.
        return {"outcome": "not applicable", "seconds": 0.0}

    def run():
        trial = copy.deepcopy(net)
        result = pp.diagnostic(trial, report_style=None, warnings_only=True, return_result_dict=True) or {}
        entries = _entries(result)
        before = _baseline(info["base"]) if info.get("base") else set()
        new = entries - before
        rows = {(table, row) for _, table, row, _ in new if row is not None}
        tables = {table for _, table, row, _ in new if row is None} | {table for table, _ in rows}
        truth = info["location"]
        if any((table, index) in rows if index is not None else table in tables for table, index, _ in truth):
            outcome = "exact"
        elif rows & near:
            outcome = "adjacent"
        elif any(table in tables for table, _, _ in truth):
            outcome = "class"
        elif new:
            outcome = "other findings"
        elif entries:
            outcome = "same as healthy"
        else:
            outcome = "nothing"
        return {"outcome": outcome, "checks": sorted(str(key) for key in result),
                "rows_named": len({(t, r) for _, t, r, _ in entries if r is not None}),
                "new_rows_named": len(rows), "new_checks": sorted({check for check, _, _, _ in new})}
    return _timed(run)


# ---------------------------------------------------------------- pudiag
def _covers(diagnostic: Any, table: str, net: Any) -> bool:
    """A finding about a table as a whole: located there, or a fix that edits most of its rows."""
    if diagnostic.location.table == table and diagnostic.location.index is None:
        return True
    rows = max(len(net[table]), 1)
    return any(len({edit.index for edit in fix.edits if edit.table == table}) > 0.5 * rows for fix in diagnostic.fixes)


def _healthy(info: dict[str, Any]) -> Any:
    import pandapower.networks as pn
    import faults
    name = info.get("base")
    if not name:
        return None
    return faults.NETWORKS[name]() if name in faults.NETWORKS else getattr(pn, name)()


def judge_pudiag(net: Any, info: dict[str, Any], near: set[tuple[str, int]]) -> dict[str, Any]:
    from pudiag import diagnose

    def run():
        report = diagnose(net, **info["options"])
        json.loads(report.to_json())  # every report has to serialise
        truth = info["location"]
        rows = {(table, index) for table, index, _ in truth if index is not None}
        whole = [table for table, index, _ in truth if index is None]

        def level(d: Any) -> str | None:
            at = (d.location.table, d.location.index)
            # a fix that rewrites a table does not name a row
            small = {(e.table, e.index) for f in d.fixes if len({(e.table, e.index) for e in f.edits}) <= 3 for e in f.edits}
            around = {(place.table, place.index) for place in d.related} | small
            if at in rows or any(_covers(d, table, net) for table in whole):
                return "exact"
            if rows & around:
                return "named"
            if at in near or around & near:
                return "adjacent"
            if d.code in info["accept"]:
                return "class"
            return None

        ordered = report.sorted()
        alarms = [d for d in ordered if d.severity in ("error", "warning")]
        notes = [d for d in ordered if d.severity == "note"]
        first = level(alarms[0]) if alarms else None
        if first:
            verdict = first
        elif not alarms:
            verdict = "nothing"
        elif alarms[0].code in SYMPTOMS:
            verdict = "symptom only"
        else:
            verdict = "wrong element"
        hit = next((d for d in alarms if level(d) in ("exact", "named")), None)
        healthy = _healthy(info) if hit is not None else None
        verified = restores = False
        if hit is not None:
            for fix in hit.fixes:
                on_truth = [e for e in fix.edits if (e.table, e.index) in rows or e.table in whole]
                if not (fix.verified and on_truth):
                    continue
                verified = True
                if healthy is not None:
                    try:
                        same = all(_same(e.value, healthy[e.table].at[e.index, e.column]) for e in on_truth)
                    except (KeyError, ValueError):
                        same = False
                    restores = restores or same
        return {"outcome": verdict, "rank": next((i for i, d in enumerate(alarms, 1) if level(d) in ("exact", "named")), None),
                "in_notes": any(level(d) in ("exact", "named") for d in notes),
                "fix_verified": verified, "fix_restores": restores,
                "errors": report.count("error"), "warnings": report.count("warning"), "notes": report.count("note"),
                "findings": [f"{d.severity}:{d.code}@{d.location}" for d in ordered][:8],
                "power_flow": report.power_flow.get("summary")}
    return _timed(run)


def _same(a: Any, b: Any) -> bool:
    try:
        return abs(float(a) - float(b)) <= 0.01 * max(abs(float(b)), 1e-9)
    except (TypeError, ValueError):
        return a == b


# ---------------------------------------------------------------- cases
def build(task: dict[str, Any]) -> tuple[Any, dict[str, Any] | None]:
    import pandapower.networks as pn
    if task["set"] == "healthy":
        return getattr(pn, task["network"])(), {"fault": "", "location": [], "options": {}, "accept": []}
    if task["set"] == "scenario":
        import scenarios
        net, info = scenarios.SCENARIOS[task["name"]]()
        return net, {"fault": info["fault"], "location": [list(place) for place in info["location"]], "options": {}, "accept": [],
                     "base": info["base"]}
    import faults
    if task["set"] == "sweep":
        net, info = faults.make_sized(task["network"], task["sweep"], task["size"], task["draw"])
    else:
        net, info = faults.make(task["network"], task["klass"], task["draw"])
    if info is not None:
        info["base"] = task["network"]
    return net, info


def run_case(task: dict[str, Any]) -> dict[str, Any]:
    warnings.filterwarnings("ignore")
    logging.disable(logging.CRITICAL)
    sys.path.insert(0, str(HERE))
    out: dict[str, Any] = {"task": task}
    try:
        net, info = build(task)
    except Exception as err:  # noqa: BLE001
        out["unavailable"] = f"{type(err).__name__}: {err}"[:200]
        return out
    if info is None:
        out["not_applicable"] = True
        return out
    out.update(fault=info["fault"], location=[list(place) for place in info["location"]], buses=int(len(net.bus)))
    near = neighbourhood(net, info)
    out["runpp"] = judge_runpp(net, info)
    out["pp_diagnostic"] = judge_pp_diagnostic(net, info, near) if task["set"] != "sweep" else {"outcome": "not run", "seconds": 0.0}
    out["pudiag"] = judge_pudiag(net, info, near)
    return out


def tasks(quick: bool) -> list[dict[str, Any]]:
    import faults
    import scenarios
    todo = [{"set": "healthy", "group": "calibration", "network": name} for name in CALIBRATION]
    todo += [{"set": "healthy", "group": "held out", "network": name} for name in HELD_OUT]
    todo += [{"set": "scenario", "name": name} for name in scenarios.SCENARIOS if not name.endswith("_ok")]
    for network in faults.NETWORKS:
        draws = 1 if network == "case1354pegase" else 3
        for klass in faults.CLASSES:
            todo += [{"set": "random", "network": network, "klass": klass, "draw": FIRST_DRAW[quick] + draw} for draw in range(draws)]
    if quick:
        todo = [t for t in todo if t.get("network") not in ("case1354pegase", "case2869pegase", "case6470rte", "case6495rte",
                                                           "case6515rte", "GBnetwork", "case3120sp", "case2848rte")][4::9]
    return todo


def _pool(todo: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], float]:
    started = time.time()
    results = []
    with multiprocessing.get_context("spawn").Pool(4, maxtasksperchild=40) as pool:
        for done, result in enumerate(pool.imap_unordered(run_case, todo, chunksize=1), 1):
            results.append(result)
            if done % 50 == 0 or done == len(todo):
                print(f"{done}/{len(todo)} after {time.time() - started:.0f} s", flush=True)
    results.sort(key=lambda r: json.dumps(r["task"], sort_keys=True))
    return results, time.time() - started


def _meta(seconds: float) -> dict[str, Any]:
    import numpy, pandapower, scipy  # noqa: E401
    return {"python": platform.python_version(), "pandapower": pandapower.__version__, "numpy": numpy.__version__,
            "scipy": scipy.__version__, "machine": platform.machine(), "cpus": multiprocessing.cpu_count(),
            "wall_seconds": round(seconds)}


def run(quick: bool) -> None:
    results, seconds = _pool(tasks(quick))
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / ("results-quick.json" if quick else "results.json")).write_text(
        json.dumps({"meta": {**_meta(seconds), "quick": quick}, "cases": results}, indent=1))
    print("wrote", len(results), "cases")


# ---------------------------------------------------------------- report
def _share(count: int, total: int) -> str:
    return f"{count}/{total}" + (f" ({100 * count / total:.0f} %)" if total else "")


def _runpp_text(r: dict[str, Any]) -> str:
    if r["outcome"] == "raises":
        return f"`{r['exception']}`" + (" (names element)" if r.get("names_element") else "")
    if r["outcome"] == "returns":
        if r["nan_buses"]:
            return f"returns, {r['nan_buses']} buses NaN"
        return "returns, voltages implausible" if r["implausible"] else "returns, looks normal"
    return r["outcome"]


def _loud(c: dict[str, Any]) -> bool:
    r = c["runpp"]
    return r["outcome"] != "returns" or bool(r["nan_buses"] or r["implausible"])


def distinct(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One case per fault: draws that hit the same element, and classes that do not depend on the draw, repeat."""
    seen, kept = set(), []
    for c in cases:
        key = (c["task"]["network"], c["task"].get("klass", c["task"].get("sweep")), c["fault"])
        if key not in seen:
            seen.add(key)
            kept.append(c)
    return kept


P_LEVELS = ("exact", "named", "adjacent", "class", "wrong element", "symptom only", "nothing")
D_LEVELS = ("exact", "adjacent", "class")


def report() -> None:
    data = json.loads((RESULTS / "results.json").read_text())
    cases, meta = data["cases"], data["meta"]
    lines = ["# Results", "",
             f"Generated by `evaluate.py` (pandapower {meta['pandapower']}, Python {meta['python']}, numpy {meta['numpy']}, "
             f"scipy {meta['scipy']}, {meta['cpus']} CPUs, {meta['machine']}; {meta['wall_seconds']} s wall time on 4 processes).",
             "Do not edit: rerun `python evaluate.py run && python evaluate.py report`.", "",
             "Levels: *exact* names the row that was changed; *named* (pudiag) has it among the related elements or in a fix of "
             "at most three rows; *adjacent* names its bus, a branch at its bus or the section it cut off; *class* names the "
             "right table or kind of problem without a row. For pudiag the level is that of its first error or warning; "
             "for pandapower.diagnostic, which has no order, the best level among the entries that are not in its output "
             "for the healthy network.", ""]

    # healthy networks
    for group, title in (("held out", "Healthy networks, group B (unseen until the first run)"),
                         ("calibration", "Healthy networks, group A (used while the rules were first written)")):
        rows = [c for c in cases if c["task"]["set"] == "healthy" and c["task"]["group"] == group]
        ran = [c for c in rows if "pudiag" in c]
        lines += [f"## {title}", "",
                  "| network | buses | runpp | pandapower.diagnostic: checks reporting, rows named | pudiag: errors, warnings, notes | pudiag findings | time diagnostic / pudiag (s) |",
                  "|---|---:|---|---|---|---|---|"]
        for c in ran:
            d, p = c["pp_diagnostic"], c["pudiag"]
            dtext = f"{len(d['checks'])}, {d['rows_named']}" if "checks" in d else d["outcome"]
            ptext = f"{p['errors']}, {p['warnings']}, {p['notes']}" if "errors" in p else f"{p['outcome']}: {p.get('exception', '')}"
            lines.append(f"| {c['task']['network']} | {c['buses']} | {_runpp_text(c['runpp'])} | {dtext} | {ptext} | "
                         f"{'; '.join(p.get('findings', [])[:3]) or '-'} | {d['seconds']:.1f} / {p['seconds']:.1f} |")
        ok = [c for c in ran if "errors" in c["pudiag"]]
        quiet_p = sum(c["pudiag"]["errors"] + c["pudiag"]["warnings"] == 0 for c in ok)
        okd = [c for c in ran if "checks" in c["pp_diagnostic"]]
        quiet_d = sum(not c["pp_diagnostic"]["checks"] for c in okd)
        lines += ["", f"Without any error or warning: pudiag {_share(quiet_p, len(ok))}, pandapower.diagnostic {_share(quiet_d, len(okd))}. "
                      f"pandapower.diagnostic crashed or timed out on {len(ran) - len(okd)}, pudiag on {len(ran) - len(ok)}.", ""]

    def verdict_table(rows: list[dict[str, Any]], key: str, label: str) -> None:
        groups: dict[str, list[dict[str, Any]]] = {}
        for c in rows:
            groups.setdefault(str(c["task"][key]), []).append(c)
        lines.extend([f"| {label} | n | runpp raises / normal-looking / NaN or implausible | pandapower.diagnostic: exact / adjacent / class | "
                      "pudiag first finding: exact / named / adjacent / class | wrong element / symptom only / nothing | "
                      "named in a note only | fix verified / restores the value |",
                      "|---|---:|---|---|---|---|---:|---|"])

        def counts(members: list[dict[str, Any]]) -> str:
            r = [c["runpp"] for c in members]
            d = [c["pp_diagnostic"]["outcome"] for c in members]
            p = [c["pudiag"] for c in members]
            applicable = sum(o != "not applicable" for o in d)
            dtext = " / ".join(str(sum(o == level for o in d)) for level in D_LEVELS) if applicable else "not applicable"
            return (f"{len(members)} | {sum(x['outcome'] == 'raises' for x in r)} / "
                    f"{sum(not _loud(c) for c in members)} / {sum(_loud(c) and c['runpp']['outcome'] == 'returns' for c in members)} | {dtext} | "
                    + " / ".join(str(sum(x["outcome"] == level for x in p)) for level in P_LEVELS[:4]) + " | "
                    + " / ".join(str(sum(x["outcome"] == level or (level == "nothing" and x["outcome"] in ("crashed", "timeout")) for x in p))
                                 for level in P_LEVELS[4:]) + " | "
                    + f"{sum(bool(x.get('in_notes')) and x['outcome'] not in ('exact', 'named') for x in p)} | "
                    + f"{sum(bool(x.get('fix_verified')) for x in p)} / {sum(bool(x.get('fix_restores')) for x in p)} |")

        for name, members in sorted(groups.items()):
            lines.append(f"| {name} | " + counts(members))
        lines.append("| **all** | " + counts(rows))
        lines.append("")

    def headline(rows: list[dict[str, Any]], title: str) -> None:
        n = len(rows)
        p = [c["pudiag"]["outcome"] for c in rows]
        applicable = [c for c in rows if c["pp_diagnostic"]["outcome"] != "not applicable"]
        d = [c["pp_diagnostic"]["outcome"] for c in applicable]
        loud = [c for c in rows if _loud(c)]
        quiet = [c for c in rows if not _loud(c)]

        def first(members, levels):
            return sum(c["pudiag"]["outcome"] in levels for c in members)

        def theirs(members, levels):
            return sum(c["pp_diagnostic"]["outcome"] in levels for c in members if c["pp_diagnostic"]["outcome"] != "not applicable")

        lines.extend([f"**{title}**: {n} distinct faults.", "",
                      "| | pudiag, first finding | pandapower.diagnostic, new entries |", "|---|---|---|",
                      f"| names the changed row (exact, or named for pudiag) | {_share(first(rows, ('exact', 'named')), n)} | {_share(theirs(rows, ('exact',)), len(d))} |",
                      f"| ... or an adjacent element | {_share(first(rows, ('exact', 'named', 'adjacent')), n)} | {_share(theirs(rows, ('exact', 'adjacent')), len(d))} |",
                      f"| ... or the right table or kind of problem | {_share(first(rows, ('exact', 'named', 'adjacent', 'class')), n)} | {_share(theirs(rows, ('exact', 'adjacent', 'class')), len(d))} |",
                      f"| blames another element first | {_share(p.count('wrong element'), n)} | not scored |",
                      f"| a symptom only / nothing | {_share(p.count('symptom only'), n)} / {_share(p.count('nothing') + p.count('crashed') + p.count('timeout'), n)} | "
                      f"other or unchanged output: {_share(len(d) - theirs(rows, ('exact', 'adjacent', 'class')), len(d))} |",
                      f"| where runpp raises or returns NaN or implausible voltages ({len(loud)}): row named | {_share(first(loud, ('exact', 'named')), len(loud))} | {_share(theirs(loud, ('exact',)), len([c for c in loud if c['pp_diagnostic']['outcome'] != 'not applicable']))} |",
                      f"| where runpp returns a normal-looking result ({len(quiet)}): row named | {_share(first(quiet, ('exact', 'named')), len(quiet))} | {_share(theirs(quiet, ('exact',)), len([c for c in quiet if c['pp_diagnostic']['outcome'] != 'not applicable']))} |",
                      f"| a verified fix on the changed row / that restores the healthy value | {_share(sum(bool(c['pudiag'].get('fix_verified')) for c in rows), n)} / {_share(sum(bool(c['pudiag'].get('fix_restores')) for c in rows), n)} | none |",
                      ""])

    scen = [c for c in cases if c["task"]["set"] == "scenario" and "pudiag" in c]
    rand_all = [c for c in cases if c["task"]["set"] == "random" and "pudiag" in c]
    rand = distinct(rand_all)
    skipped = sum(1 for c in cases if c["task"]["set"] == "random" and c.get("not_applicable"))
    lines += ["## Random faults", "",
              f"{len(rand_all)} cases were run, {len(rand)} of them distinct (a draw can hit the same element twice, and five classes do not "
              f"depend on the draw); {skipped} combinations of class and network do not apply. All numbers below count distinct faults.", ""]
    headline(rand, "All classes")
    lines += ["By fault class:", ""]
    verdict_table(rand, "klass", "fault class")
    lines += ["By network:", ""]
    verdict_table(rand, "network", "network")

    lines += ["## Hand-written scenarios (the rules were developed against these)", ""]
    headline(scen, "Scenarios")
    lines += ["| scenario | fault | runpp | pandapower.diagnostic | pudiag | fix verified / restores | pudiag findings |", "|---|---|---|---|---|---|---|"]
    for c in scen:
        d, p = c["pp_diagnostic"], c["pudiag"]
        lines.append(f"| {c['task']['name']} | {c['fault']} | {_runpp_text(c['runpp'])} | {d['outcome']} ({', '.join(d.get('new_checks', [])[:2]) or '-'}) | "
                     f"{p['outcome']} | {'yes' if p.get('fix_verified') else '-'} / {'yes' if p.get('fix_restores') else '-'} | "
                     f"{'; '.join(p.get('findings', [])[:2]) or '-'} |")
    lines.append("")

    broken = scen + rand
    raised = [c for c in broken if c["runpp"]["outcome"] == "raises"]
    messages: dict[str, int] = {}
    for c in raised:
        r = c["runpp"]
        text = f"{r['exception']}: {re.sub(r'[0-9]+', 'N', r['message'])[:110]}"
        messages[text] = messages.get(text, 0) + 1
    lines += ["## What runpp says when it raises", "",
              f"{len(raised)} of the {len(broken)} broken networks raise; in {sum(bool(c['runpp'].get('names_element')) for c in raised)} "
              "of them the message contains the faulty element.", "",
              "| count | exception and message (numbers replaced by N) |", "|---:|---|"]
    lines += [f"| {count} | `{text}` |" for text, count in sorted(messages.items(), key=lambda kv: -kv[1])[:12]]
    crashes = [c for c in broken if c["pudiag"]["outcome"] in ("crashed", "timeout")]
    dcrash = [c for c in broken if c["pp_diagnostic"]["outcome"] in ("crashed", "timeout")]

    def median(tool: str) -> str:
        values = [c[tool]["seconds"] for c in broken if c[tool]["outcome"] != "not applicable"]
        return f"{statistics.median(values):.2f}" if values else "-"
    alarms = [c["pudiag"]["errors"] + c["pudiag"]["warnings"] for c in broken if "errors" in c["pudiag"]]
    lines += ["", "## Robustness, volume and time", "",
              f"On the {len(broken)} broken networks pudiag crashed or timed out on {len(crashes)}, pandapower.diagnostic on {len(dcrash)}. "
              "Every pudiag report was also serialised to JSON.",
              f"Errors and warnings per broken network from pudiag: median {statistics.median(alarms):g}, mean {statistics.mean(alarms):.2f}, "
              f"largest {max(alarms)}. Rows named by pandapower.diagnostic that are not named on the healthy network: median "
              f"{statistics.median(c['pp_diagnostic'].get('new_rows_named', 0) for c in broken if 'checks' in c['pp_diagnostic']):g}, "
              f"largest {max(c['pp_diagnostic'].get('new_rows_named', 0) for c in broken if 'checks' in c['pp_diagnostic'])}.",
              f"Median time per broken network: runpp {median('runpp')} s, pandapower.diagnostic {median('pp_diagnostic')} s, "
              f"pudiag {median('pudiag')} s.", ""]
    if crashes:
        lines += ["pudiag failures:", ""] + [f"- {json.dumps(c['task'])}: {c['pudiag'].get('exception', 'timeout')} {c['pudiag'].get('message', '')}" for c in crashes[:10]]
    (RESULTS / "summary.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


# ---------------------------------------------------------------- sweep
def sweep() -> None:
    import faults
    todo = [{"set": "sweep", "network": network, "sweep": name, "size": size, "draw": draw}
            for name, (_, sizes) in faults.SWEEPS.items() for size in sizes
            for network in ("mv_oberrhein", "case118", "example_multivoltage") for draw in range(5)]
    results, seconds = _pool(todo)
    (RESULTS / "sweep.json").write_text(json.dumps({"meta": _meta(seconds), "cases": results}, indent=1))
    lines = ["# Detection against the size of the fault", "",
             "Generated by `python evaluate.py sweep`: 15 elements per size (5 on each of mv_oberrhein, case118, example_multivoltage); "
             "every size of a sweep hits the same 15 elements. *Shows* counts the cases where runpp raises or returns NaN or implausible "
             "voltages; *first finding* those where pudiag's first error or warning names the changed row; *note only* those where "
             "nothing but a note names it.", ""]
    for name, (_, sizes) in faults.SWEEPS.items():
        lines += [f"## {name}", "", "| size | cases | shows in runpp | pudiag first finding | note only | wrong element or symptom first | nothing |",
                  "|---:|---:|---:|---:|---:|---:|---:|"]
        for size in sizes:
            rows = [c for c in results if c["task"]["sweep"] == name and c["task"]["size"] == size and "pudiag" in c]
            p = [c["pudiag"] for c in rows]
            hit = [x["outcome"] in ("exact", "named") for x in p]
            lines.append(f"| {size:g} | {len(rows)} | {sum(_loud(c) for c in rows)} | {sum(hit)} | "
                         f"{sum(bool(x.get('in_notes')) and not h for x, h in zip(p, hit))} | "
                         f"{sum(x['outcome'] in ('wrong element', 'symptom only', 'adjacent', 'class') for x in p)} | "
                         f"{sum(x['outcome'] == 'nothing' and not x.get('in_notes') for x in p)} |")
        lines.append("")
    (RESULTS / "sweep.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


def samples() -> None:
    import pandapower as pp
    import scenarios
    sys.path.insert(0, str(HERE))
    from pudiag import diagnose
    warnings.filterwarnings("ignore")
    out = RESULTS / "samples"
    out.mkdir(parents=True, exist_ok=True)
    for name in ("case118_load_x1000", "oberrhein_trafo_shift_ring_closed", "oberrhein_island", "oberrhein_line_x0", "oberrhein_trafo_sn_kva"):
        net, info = scenarios.SCENARIOS[name]()
        parts = [f"Scenario {name}: {info['fault']}", "", "=" * 30 + " pandapower.runpp(net)"]
        try:
            trial = copy.deepcopy(net)
            pp.runpp(trial)
            parts.append(f"returns normally; net.converged = {trial.converged}; "
                         f"{int(trial.res_bus.vm_pu[trial.bus.in_service].isna().sum())} in-service buses have NaN results")
        except Exception as err:  # noqa: BLE001
            parts.append(f"{type(err).__name__}: {err}")
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        logger = logging.getLogger("pandapower")
        logger.addHandler(handler)
        try:
            pp.diagnostic(copy.deepcopy(net), report_style="compact", warnings_only=True, return_result_dict=False)
        except Exception as err:  # noqa: BLE001
            stream.write(f"{type(err).__name__}: {err}")
        logger.removeHandler(handler)
        parts += ["", "=" * 30 + ' pandapower.diagnostic(net, report_style="compact", warnings_only=True)', stream.getvalue().strip()]
        parts += ["", "=" * 30 + " pudiag.diagnose(net).to_text()", diagnose(net).to_text(), ""]
        (out / f"{name}.txt").write_text("\n".join(parts))
        print("wrote", out / f"{name}.txt")


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "run":
        run("--quick" in sys.argv)
    elif command == "report":
        report()
    elif command == "sweep":
        sweep()
    elif command == "samples":
        samples()
    else:
        sys.exit(__doc__)
