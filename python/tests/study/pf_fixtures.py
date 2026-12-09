"""The written PowerFactory handover package and fake PowerFactory exports built from it (part 6 tests)."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
HANDOVER = REPO / "docs/study/results/pf_handover/T4"
RESULTS = REPO / "docs/study/results"
SCRIPTS = REPO / "docs/study/powerfactory/scripts"
INTERFACE = SCRIPTS / "pf_interface.json"


def texts() -> dict[str, str]:
    from perunit_study.pf import handover

    return handover.read(HANDOVER)


def rows(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


def exports_spec() -> dict[str, list[str]]:
    data = json.loads(INTERFACE.read_text(encoding="utf-8"))
    return {k: v for k, v in data["exports"].items() if not k.startswith("_")}


def write_csv(path: Path, columns, records) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=columns, lineterminator="\n")
        w.writeheader()
        for r in records:
            w.writerow({c: r.get(c, "") for c in columns})


OFFSET = 0.001  # added by the fake PowerFactory to every value it copies from the engine


def _plus(v: str) -> str:
    try:
        return repr(float(v) + OFFSET)
    except ValueError:
        return v


def fake_exports(directory: Path, *, skip: tuple[str, ...] = (), drop_first: tuple[str, ...] = ()) -> Path:
    """PowerFactory exports as the scripts would write them, values = engine + OFFSET.

    skip: export files not written; drop_first: files whose first data row is left out.
    """
    t = texts()
    spec = exports_spec()
    out: dict[str, list[dict]] = {}
    out["pkg0_bus.csv"] = [{**r, "vm_pu": _plus(r["vm_pu"]), "va_degree": _plus(r["va_degree"]), "u_kv": _plus(r["u_kv"])}
                           for r in rows(t["reference/bus.csv"])]
    out["pkg0_branch.csv"] = [{**r, **{c: _plus(r[c]) for c in spec["pkg0_branch.csv"][2:]}} for r in rows(t["reference/branch.csv"])]
    out["pkg0_source.csv"] = [{**r, "p_mw": _plus(r["p_mw"]), "q_mvar": _plus(r["q_mvar"])} for r in rows(t["reference/source.csv"])]
    out["pkg0_summary.csv"] = [{"cell_id": r["cell_id"], "converged": 1, "loss_mw": _plus(r["loss_mw"])} for r in rows(t["reference/cells.csv"])]
    cases, buses = [], []
    for r in rows(t["reference/adopted_margins.csv"]):
        scenario, mode = r["cell_id"].split("@")
        section, _, event = scenario.split("|")
        key = {"section_id": section, "mode_id": mode, "event_id": event}
        if key not in cases:
            cases.append(key)
    out["pkg2_cases.csv"] = [{**k, "converged": 1, "loss_mw": 0.1, "grid_p_mw": 1.0, "grid_q_mvar": 0.2} for k in cases]
    out["pkg2_bus.csv"] = [{**k, "bus_id": b, "vm_pu": v} for k in cases[:3] for b, v in (("BUS_LOAD_10_I", 0.95), ("BUS_NEW_35_I", 1.02))]
    out["pkg2_branch.csv"] = [{**k, "branch_id": b, "loading_percent": v} for k in cases[:3] for b, v in (("TR_MAIN_I", 40.0), ("LINE_BESS_A", 20.0))]
    out["pkg2_violations.csv"] = [{**cases[0], "element_id": "BUS_LOAD_10_I", "quantity": "vm_pu", "value": 0.95, "limit": "0.97..1.07", "as_reported_by": "fake"}]
    env = []
    for r in rows(t["reference/sc_max.csv"]):
        if r["allowed"] == "1":
            env.append({"mode_id": r["mode_id"], "event_id": r["event_id"], "bus_id": r["bus_id"], "fault_type": "3psc", "case": "max",
                        "method": "IEC60909-2016", "ik_ka": _plus(r["ik_max_ka"]), "ip_ka": _plus(r["ip_max_ka"]), "i3i0_ka": "NA"})
            env.append({**env[-1], "fault_type": "spgf", "method": "complete", "i3i0_ka": 1.0})
    for r in rows(t["reference/sc_min.csv"]):
        if r["allowed"] == "1":
            env.append({"mode_id": r["mode_id"], "event_id": r["event_id"], "bus_id": r["bus_id"], "fault_type": "3psc", "case": "min",
                        "method": "IEC60909-2016", "ik_ka": _plus(r["ik_min_sources_ka"]), "ip_ka": "NA", "i3i0_ka": "NA"})
    out["pkg4_envelope.csv"] = env
    motor = []
    cover = {r["mode_id"] for r in rows(t["reference/sc_max.csv"])}
    for r in rows((RESULTS / "e4/T4/motor_start.csv").read_text(encoding="utf-8")):
        state = r["scenario"].split("|")[0]
        if r["mode"] in cover and r["passed"] == "1" and not any(m["state_id"] == state and m["mode_id"] == r["mode"] for m in motor):
            motor.append({"state_id": state, "mode_id": r["mode"], "motor_id": r["motor"], "bus_id": "BUS_LOAD_10_I",
                          "vm_before_pu": _plus(r["vm_before_pu"]), "vm_during_pu": _plus(r["vm_during_pu"]), "i_start_ka": 0.5})
    out["pkg7_motor.csv"] = motor
    for name, records in out.items():
        if name in skip:
            continue
        write_csv(directory / name, spec[name], records[1:] if name in drop_first else records)
    return directory
