"""Three tools on the same broken networks: what each one tells the user.

  runpp               what pandapower says when the power flow is run
  pandapower.diagnostic  pandapower's own diagnostic function
  pudiag              the prototype in this directory

Usage:  python evaluate.py run [--quick]     run everything, write results/results.json
        python evaluate.py report            write results/summary.md from results.json
        python evaluate.py samples           write side-by-side reports for a few cases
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

#: Healthy networks nobody looked at while the rules were written.
HELD_OUT = [
    "case4gs", "case5", "case6ww", "case11_iwamoto", "case24_ieee_rts", "case33bw", "case_illinois200",
    "case1888rte", "case2848rte", "case3120sp", "case6470rte", "case6495rte", "case6515rte", "GBnetwork",
    "GBreducednetwork", "iceland", "create_cigre_network_hv", "create_cigre_network_lv", "example_simple",
    "four_loads_with_branches_out", "simple_mv_open_ring_net", "panda_four_load_branch",
    "kb_extrem_landnetz_freileitung", "kb_extrem_landnetz_kabel", "kb_extrem_vorstadtnetz_1",
    "create_kerber_landnetz_freileitung_1", "create_kerber_vorstadtnetz_kabel_1", "create_kerber_dorfnetz",
    "create_synthetic_voltage_control_lv_network", "lv_schutterwald",
]
#: Healthy networks used while the rules were written.
CALIBRATION = [
    "case9", "case14", "case30", "case118", "case300", "case1354pegase", "mv_oberrhein", "example_multivoltage",
    "create_cigre_network_mv", "case_ieee30", "case39", "case57", "case89pegase", "case2869pegase",
    # Seen in a smoke run of this script, so no longer held out. case145 led to a
    # correction (negative vk_percent is how pandapower writes an equivalent).
    "case145", "create_dickert_lv_network", "simple_four_bus_system",
]
#: The full run draws its random faults with other seeds than the smoke runs (0 to 2)
#: and than the first full run with the frozen rules (100 to 102, results/frozen) did.
FIRST_DRAW = {False: 200, True: 0}


class _Timeout(Exception):
    pass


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
def _elements(obj: Any, under: str | None = None) -> set[tuple[str, int]]:
    """Every (table, index) a result of pandapower.diagnostic names. Generous:
    any integer below a key that names a table counts as an index of it."""
    import numpy as np
    found: set[tuple[str, int]] = set()
    if isinstance(obj, dict):
        for key, value in obj.items():
            found |= _elements(value, ALL_ALIASES.get(key, under) if isinstance(key, str) else under)
    elif isinstance(obj, (list, tuple, set)):
        for value in obj:
            found |= _elements(value, under)
    elif isinstance(obj, (int, np.integer)) and not isinstance(obj, bool) and under is not None:
        found.add((under, int(obj)))
    return found


def _tables(obj: Any) -> set[str]:
    """Tables a result mentions with a non-empty value."""
    found: set[str] = set()
    if isinstance(obj, dict):
        for key, value in obj.items():
            if isinstance(key, str) and key in ALL_ALIASES and (value is True or (not isinstance(value, bool) and value)):
                found.add(ALL_ALIASES[key])
            found |= _tables(value)
    elif isinstance(obj, (list, tuple, set)):
        for value in obj:
            found |= _tables(value)
    return found


_BASELINES: dict[str, tuple[set, set]] = {}


def _baseline(name: str) -> tuple[set, set]:
    """What pandapower.diagnostic names on the healthy network a fault was put into."""
    if name not in _BASELINES:
        import pandapower as pp
        import pandapower.networks as pn
        import faults
        net = faults.NETWORKS[name]() if name in faults.NETWORKS else getattr(pn, name)()
        result = pp.diagnostic(net, report_style=None, warnings_only=True, return_result_dict=True) or {}
        _BASELINES[name] = (_elements(result), _tables(result))
    return _BASELINES[name]


def judge_pp_diagnostic(net: Any, info: dict[str, Any], base: str | None = None) -> dict[str, Any]:
    import pandapower as pp

    def run():
        trial = copy.deepcopy(net)
        result = pp.diagnostic(trial, report_style=None, warnings_only=True, return_result_dict=True) or {}
        named = _elements(result)
        tables = _tables(result)
        hit = any((table, index) in named if index is not None else table in tables for table, index, _ in info["location"])
        outcome = "names element" if hit else ("other findings" if result else "nothing")
        out = {"outcome": outcome, "checks": sorted(str(key) for key in result), "elements_named": len(named)}
        if base is not None:
            # Named because of the fault, or named on the healthy network as well?
            before, tables_before = _baseline(base)
            out["attributable"] = any((table, index) in named - before if index is not None else table in tables - tables_before
                                      for table, index, _ in info["location"])
        return out
    return _timed(run)


# ---------------------------------------------------------------- pudiag
def _covers(diagnostic: Any, table: str, net: Any) -> bool:
    """A finding about a table as a whole: located there, or a fix that edits most of its rows."""
    if diagnostic.location.table == table and diagnostic.location.index is None:
        return True
    rows = max(len(net[table]), 1)
    return any(len({edit.index for edit in fix.edits if edit.table == table}) > 0.5 * rows for fix in diagnostic.fixes)


def judge_pudiag(net: Any, info: dict[str, Any]) -> dict[str, Any]:
    from pudiag import diagnose

    def run():
        report = diagnose(net, **info["options"])
        alarms = [d for d in report.sorted() if d.severity in ("error", "warning")]
        truth = info["location"]
        primary = named = None
        verified = False
        for position, d in enumerate(alarms, 1):
            at = (d.location.table, d.location.index)
            around = {(place.table, place.index) for place in d.related} | {(e.table, e.index) for f in d.fixes for e in f.edits}
            exact = any(at == (table, index) if index is not None else _covers(d, table, net) for table, index, _ in truth)
            exact = exact or d.code in info["accept"]
            near = any(index is not None and (table, index) in around for table, index, _ in truth)
            if primary is None and exact:
                primary = position
            if named is None and (exact or near):
                named = position
                verified = any(fix.verified for fix in d.fixes)
        if primary == 1:
            verdict = "exact, first"
        elif named == 1:
            verdict = "named, first"
        elif named is not None and named <= 3:
            verdict = "named, top 3"
        elif named is not None:
            verdict = "named, lower"
        elif alarms:
            verdict = "other findings"
        else:
            verdict = "nothing"
        return {"outcome": verdict, "rank": named, "fix_verified": bool(verified and named is not None),
                "errors": report.count("error"), "warnings": report.count("warning"), "notes": report.count("note"),
                "findings": [f"{d.severity}:{d.code}@{d.location}" for d in report.sorted()][:8],
                "power_flow": report.power_flow.get("summary")}
    return _timed(run)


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
    out["runpp"] = judge_runpp(net, info)
    out["pp_diagnostic"] = judge_pp_diagnostic(net, info, info.get("base"))
    out["pudiag"] = judge_pudiag(net, info)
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


def run(quick: bool) -> None:
    import numpy, pandapower, scipy  # noqa: E401
    todo = tasks(quick)
    started = time.time()
    results = []
    with multiprocessing.get_context("spawn").Pool(4, maxtasksperchild=40) as pool:
        for done, result in enumerate(pool.imap_unordered(run_case, todo, chunksize=1), 1):
            results.append(result)
            if done % 25 == 0 or done == len(todo):
                print(f"{done}/{len(todo)} after {time.time() - started:.0f} s", flush=True)
    results.sort(key=lambda r: json.dumps(r["task"], sort_keys=True))
    RESULTS.mkdir(exist_ok=True)
    meta = {"python": platform.python_version(), "pandapower": pandapower.__version__, "numpy": numpy.__version__,
            "scipy": scipy.__version__, "machine": platform.machine(), "cpus": multiprocessing.cpu_count(),
            "wall_seconds": round(time.time() - started), "quick": quick}
    (RESULTS / ("results-quick.json" if quick else "results.json")).write_text(json.dumps({"meta": meta, "cases": results}, indent=1))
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


def report() -> None:
    data = json.loads((RESULTS / "results.json").read_text())
    cases, meta = data["cases"], data["meta"]
    lines = ["# Results", "",
             f"Generated by `evaluate.py` (pandapower {meta['pandapower']}, Python {meta['python']}, numpy {meta['numpy']}, "
             f"scipy {meta['scipy']}, {meta['cpus']} CPUs, {meta['machine']}; {meta['wall_seconds']} s wall time on 4 processes).",
             "Do not edit: rerun `python evaluate.py run && python evaluate.py report`.", ""]

    # healthy networks
    for group, title in (("held out", "Healthy networks, group B (held out until the first full run, see results/frozen)"),
                         ("calibration", "Healthy networks, group A (used while the rules were first written)")):
        rows = [c for c in cases if c["task"]["set"] == "healthy" and c["task"]["group"] == group]
        ran = [c for c in rows if "pudiag" in c]
        lines += [f"## {title}", "",
                  "| network | buses | runpp | pandapower.diagnostic: checks reporting, elements named | pudiag: errors, warnings, notes | pudiag findings | time diagnostic / pudiag (s) |",
                  "|---|---:|---|---|---|---|---|"]
        for c in ran:
            d, p = c["pp_diagnostic"], c["pudiag"]
            dtext = f"{len(d['checks'])}, {d['elements_named']}" if "checks" in d else d["outcome"]
            ptext = f"{p['errors']}, {p['warnings']}, {p['notes']}" if "errors" in p else p["outcome"]
            lines.append(f"| {c['task']['network']} | {c['buses']} | {_runpp_text(c['runpp'])} | {dtext} | {ptext} | "
                         f"{'; '.join(p.get('findings', [])[:3]) or '-'} | {d['seconds']:.1f} / {p['seconds']:.1f} |")
        ok = [c for c in ran if "errors" in c["pudiag"]]
        quiet_p = sum(c["pudiag"]["errors"] + c["pudiag"]["warnings"] == 0 for c in ok)
        okd = [c for c in ran if "checks" in c["pp_diagnostic"]]
        quiet_d = sum(not c["pp_diagnostic"]["checks"] for c in okd)
        lines += ["", f"Without any error or warning: pudiag {_share(quiet_p, len(ok))}, pandapower.diagnostic {_share(quiet_d, len(okd))}. "
                      f"pandapower.diagnostic crashed or timed out on {len(ran) - len(okd)}, pudiag on {len(ran) - len(ok)}. "
                      f"Not available in this pandapower version: {', '.join(c['task']['network'] for c in rows if 'unavailable' in c) or 'none'}.", ""]

    def verdict_table(rows: list[dict[str, Any]], key: str, label: str) -> None:
        groups: dict[str, list[dict[str, Any]]] = {}
        for c in rows:
            groups.setdefault(c["task"][key], []).append(c)
        lines.extend([f"| {label} | n | runpp raises / returns normal-looking / returns odd or NaN | pandapower.diagnostic names the element | "
                      "of which not named on the healthy network too | "
                      "pudiag: exact first | named first | named top 3 | other findings | nothing | fix verified |",
                      "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|"])
        total = {k: 0 for k in ("n", "raises", "normal", "odd", "dnames", "dfresh", "exact", "named1", "top3", "other", "nothing", "verified")}
        for name, members in sorted(groups.items()):
            row = {k: 0 for k in total}
            for c in members:
                r, d, p = c["runpp"], c["pp_diagnostic"], c["pudiag"]
                row["n"] += 1
                row["raises"] += r["outcome"] == "raises"
                row["normal"] += r["outcome"] == "returns" and not r["nan_buses"] and not r["implausible"]
                row["odd"] += r["outcome"] == "returns" and bool(r["nan_buses"] or r["implausible"])
                row["dnames"] += d["outcome"] == "names element"
                row["dfresh"] += bool(d.get("attributable"))
                row["exact"] += p["outcome"] == "exact, first"
                row["named1"] += p["outcome"] == "named, first"
                row["top3"] += p["outcome"] in ("named, top 3", "named, lower")
                row["other"] += p["outcome"] in ("other findings", "crashed", "timeout")
                row["nothing"] += p["outcome"] == "nothing"
                row["verified"] += bool(p.get("fix_verified"))
            for k in total:
                total[k] += row[k]
            lines.append(f"| {name} | {row['n']} | {row['raises']} / {row['normal']} / {row['odd']} | {row['dnames']} | {row['dfresh']} | {row['exact']} | "
                         f"{row['named1']} | {row['top3']} | {row['other']} | {row['nothing']} | {row['verified']} |")
        n = total["n"]
        lines.append(f"| **all** | **{n}** | {total['raises']} / {total['normal']} / {total['odd']} | {_share(total['dnames'], n)} | {_share(total['dfresh'], n)} | "
                     f"{_share(total['exact'], n)} | {_share(total['named1'], n)} | {_share(total['top3'], n)} | {_share(total['other'], n)} | "
                     f"{_share(total['nothing'], n)} | {_share(total['verified'], n)} |")
        lines.append("")

    scen = [c for c in cases if c["task"]["set"] == "scenario" and "pudiag" in c]
    lines += ["## Hand-written scenarios (the rules were developed against these)", "",
              "| scenario | fault | runpp | pandapower.diagnostic (elements named; * = the faulty one is not named on the healthy network too) | pudiag | fix verified | pudiag findings |", "|---|---|---|---|---|---|---|"]
    for c in scen:
        d, p = c["pp_diagnostic"], c["pudiag"]
        lines.append(f"| {c['task']['name']} | {c['fault']} | {_runpp_text(c['runpp'])} | {d['outcome']}{'*' if d.get('attributable') else ''} ({d.get('elements_named', '-')}) | "
                     f"{p['outcome']} | {'yes' if p.get('fix_verified') else '-'} | {'; '.join(p.get('findings', [])[:2]) or '-'} |")
    lines.append("")
    rand = [c for c in cases if c["task"]["set"] == "random" and "pudiag" in c]
    skipped = sum(1 for c in cases if c["task"]["set"] == "random" and c.get("not_applicable"))
    lines += ["## Random faults (drawn after the rules were frozen)", "",
              f"{len(rand)} cases; {skipped} combinations of class and network do not apply (no such element). By fault class:", ""]
    verdict_table(rand, "klass", "fault class")
    lines += ["By network:", ""]
    verdict_table(rand, "network", "network")

    # what runpp says
    messages: dict[str, int] = {}
    for c in scen + rand:
        r = c["runpp"]
        if r["outcome"] == "raises":
            text = f"{r['exception']}: {re.sub(r'[0-9]+', 'N', r['message'])[:110]}"
            messages[text] = messages.get(text, 0) + 1
    raised = [c for c in scen + rand if c["runpp"]["outcome"] == "raises"]
    lines += ["## What runpp says when it raises", "",
              f"{len(raised)} of the {len(scen) + len(rand)} broken networks raise; in {sum(bool(c['runpp'].get('names_element')) for c in raised)} "
              "of them the message contains the faulty element.", "",
              "| count | exception and message (numbers replaced by N) |", "|---:|---|"]
    lines += [f"| {count} | `{text}` |" for text, count in sorted(messages.items(), key=lambda kv: -kv[1])[:12]]
    crashes = [c for c in scen + rand if c["pudiag"]["outcome"] in ("crashed", "timeout")]
    dcrash = [c for c in scen + rand if c["pp_diagnostic"]["outcome"] in ("crashed", "timeout")]
    import statistics
    def median(tool: str, rows: list[dict[str, Any]]) -> str:
        values = [c[tool]["seconds"] for c in rows]
        return f"{statistics.median(values):.2f}" if values else "-"
    lines += ["", "## Robustness and time", "",
              f"On the {len(scen) + len(rand)} broken networks pudiag crashed or timed out on {len(crashes)}, pandapower.diagnostic on {len(dcrash)}.",
              f"Median time per broken network: runpp {median('runpp', scen + rand)} s, pandapower.diagnostic {median('pp_diagnostic', scen + rand)} s, "
              f"pudiag {median('pudiag', scen + rand)} s.", ""]
    if crashes:
        lines += ["pudiag failures:", ""] + [f"- {json.dumps(c['task'])}: {c['pudiag'].get('exception', 'timeout')} {c['pudiag'].get('message', '')}" for c in crashes[:10]]
    (RESULTS / "summary.md").write_text("\n".join(lines) + "\n")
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
    elif command == "samples":
        samples()
    else:
        sys.exit(__doc__)
