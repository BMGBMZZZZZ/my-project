"""Annual AC load-current envelope for the two connected S7 drawing reference modes."""
import argparse
import json
import sys

from study_s7 import HERE, M, cases, save, topology
from mgflow import qsts


def run(regime, scenario):
    state = "G01" if regime == "grid" else "I01_PV_2ESS"
    args = next(p for p in cases() if p[0:2] == ("drawing_5_2_7", state))
    cfg, model, switches, live, _ = topology(*args)
    if regime == "grid":
        model.sbus[1] = "L2"
        # With an ideal closed switch the native tie CT uses KCL on its second
        # endpoint. Choose the side with no reference injection for each regime.
        model.ties = [(sid, "L2", "L1") if sid == "BC10" else (sid, a, b)
                      for sid, a, b in model.ties]
    rec = {"id": "G01" if regime == "grid" else "I01", "regime": regime, "switches": switches}
    shapes = M.load_shapes()
    assert len(shapes) == 8760
    _, summary, currents, _ = qsts.run_mode(model, rec, scenario, shapes)
    assert summary["hours"] == 8760 and summary["nonconverged_h"] == 0
    tag = f"load_{regime}_{scenario}"
    save(tag + ".csv", [dict(regime=regime, scenario=scenario, **r) for r in currents])
    (HERE / (tag + ".json")).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf8")
    print(tag, summary["pf_runs"], summary["runpp_checks"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("regime", choices=["grid", "island"])
    parser.add_argument("scenario", choices=["base", "stress"])
    args = parser.parse_args()
    run(args.regime, args.scenario)
