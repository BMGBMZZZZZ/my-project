"""Element-level hourly active power for one year, from the step-1 type curves.

Rule given by the project lead on 2026-12-09: the year group Y0001 of the
step-2 adapted copy (``input/p_curves.csv``); each type split over its
elements with the shares of step 2 (``allocation.json``); the motors split
out of the important load with the hourly motor power of the step-1 load
data, as ``split_motor.py`` does for a section; the mode of each hour is
the preferred mode of the criteria table without contingency, for the
grid availability that the hour's ``STATE`` stands for.

Nothing else is assumed: a type with a share rule other than ``equal``, a
wind column that is not zero, a state other than G and I, or an hour that
fails one of the checks of ``split_motor.py`` stops the run.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from .common import Inputs, read_json_file, read_rows

GROUP = "Y0001"
TYPES = ("PV", "WT", "BESS", "DG", "GRID", "LOAD_IMP", "LOAD_NON")
MOTOR_COLUMNS = {"MOTOR_I": "P_motor_1_kw", "MOTOR_II": "P_motor_2_kw"}  # split_motor.py --motor, as step 2 ran it
STATE_AVAILABILITY = {"G": "BOTH", "I": "NONE"}  # grid connected with the main PCC in use / islanded
TOL = 1e-6


def _equal(total: float, names: Sequence[str]) -> dict[str, float]:
    return {n: total / len(names) for n in names}


def decompose(type_p: Mapping[str, float], load_row: Mapping[str, str], allocation: Mapping[str, Any], elements: Sequence[str]) -> dict[str, float]:
    """One hour: type totals (MW, generation positive) -> element powers, the motors split out."""
    out = {e: 0.0 for e in elements}
    names = allocation["names"]
    for kind in ("PV", "BESS", "LOAD_IMP", "LOAD_NON"):
        rule = allocation["types"][kind].get("rule")
        if rule != "equal":
            raise ValueError(f"allocation rule {rule!r} of {kind} is not the one the handover implements")
        out.update(_equal(type_p[kind], names[kind]))
    for kind in ("DG", "GRID"):
        (name,) = names[kind]
        out[name] = type_p[kind]
    if abs(type_p["WT"]) > TOL or allocation["types"]["WT"]["n"] != 0:
        raise ValueError("wind power in a network without wind turbines")
    motors = {m: float(load_row[c]) / 1e3 for m, c in MOTOR_COLUMNS.items()}
    hosts = names["LOAD_IMP"]
    important = -type_p["LOAD_IMP"]
    rest = important - sum(motors.values())
    if rest < -TOL:
        raise ValueError(f"important load {important} MW below the motors {sum(motors.values())} MW")
    for m, p in motors.items():
        out[m] = -p
    for h in hosts:
        out[h] = -rest / len(hosts)
    return out


def year(inp: Inputs, elements: Sequence[str]) -> tuple[list[str], list[dict[str, Any]], dict[str, Any]]:
    root = inp.sections_root / "projects" / "tr4"
    curves = read_rows(root / "input" / "p_curves.csv")
    load = read_rows(root / "source" / "TR4_load_8760_v0_2.csv")
    allocation = read_json_file(root / "allocation.json")
    ratings = {r["feeder"]: float(r["rating"]) for r in read_rows(root / "out" / "feeder_map.csv")}
    preferred = {r["availability"]: r["mode"] for r in inp.criteria_table if r["event"] == "NONE" and r["order"] == "首选"}
    if len(curves) != 8760 or len(load) != 8760:
        raise ValueError(f"{len(curves)} hours of curves, {len(load)} of load data; 8760 expected")
    cols = ["hour", "timestamp", "state", "availability", "mode_id", "operation_state", *[f"{e}_p_mw" for e in elements]]
    rows, states = [], {}
    for h, (c, ld) in enumerate(zip(curves, load)):
        if int(c["hour"]) != h:
            raise ValueError(f"hour {c['hour']} at row {h}")
        type_p = {t: float(c[f"{GROUP}__P_{t}"]) for t in TYPES}
        state = c[f"{GROUP}__STATE"]
        if state not in STATE_AVAILABILITY:
            raise ValueError(f"hour {h}: state {state!r} has no grid availability in the rule")
        total_load = float(ld["P_load_kw"]) / 1e3
        if abs(total_load + type_p["LOAD_IMP"] + type_p["LOAD_NON"]) > 1e-3:  # split_motor.py check a
            raise ValueError(f"hour {h}: load data {total_load} MW against the curves {-(type_p['LOAD_IMP'] + type_p['LOAD_NON'])} MW")
        p = decompose(type_p, ld, allocation, elements)
        for m in MOTOR_COLUMNS:  # check b: within the electric rating
            if -p[m] > ratings[m] + TOL:
                raise ValueError(f"hour {h}: {m} {-p[m]} MW above its rating {ratings[m]} MW")
        if abs(sum(p.values()) - sum(type_p.values())) > 1e-6:  # check c: the balance is unchanged
            raise ValueError(f"hour {h}: elements do not add up to the types")
        availability = STATE_AVAILABILITY[state]
        states[state] = states.get(state, 0) + 1
        rows.append({"hour": h, "timestamp": ld["timestamp"], "state": state, "availability": availability, "mode_id": preferred[availability],
                     "operation_state": ld["operation_state"], **{f"{e}_p_mw": round(p[e], 9) + 0.0 for e in elements}})
    info = {"group": GROUP, "hours": len(rows), "states": states, "modes": sorted({r["mode_id"] for r in rows}),
            "files": [str(Path("projects/tr4") / x) for x in ("input/p_curves.csv", "source/TR4_load_8760_v0_2.csv", "allocation.json", "out/feeder_map.csv")]}
    return cols, rows, info
