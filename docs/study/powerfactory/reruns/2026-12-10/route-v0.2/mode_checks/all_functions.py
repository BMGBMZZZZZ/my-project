"""Full S7 formula catalogue on the connected bus sections of the engineering drawing."""
import csv
import math
import sys
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"scheme7"))
import study_s7 as study
from mgflow import protection as pr
import numpy as np


def write(name, rows):
    with (HERE/name).open("w",encoding="utf-8-sig",newline="") as file:
        writer=csv.DictWriter(file,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main():
    rows, audits = [], []
    wanted={"G01","I01_PV_2ESS","I01_2ESS","I01_ES2"}
    for args in study.cases():
        layout,state,grid,tie,ess,pv,motor,dg,anchor = args
        if layout!="drawing_5_2_7" or state not in wanted:
            continue
        cfg, model, mode, live, relays = study.topology(*args)
        regime="grid" if grid else "island"
        ilmax={}
        for scenario in ("base","stress"):
            for entry in study.read(study.HERE/f"load_{regime}_{scenario}.csv"):
                key=entry["branch"]
                ilmax[key]=max(ilmax.get(key,0.),float(entry["i_lmax_a"]))
        for branch in model.branches:
            if branch["role"].startswith("col_"):
                ilmax[branch["t"]]=ilmax[branch["id"]]
        assert next(r for r in relays if r["id"]=="IN1")["bus"]=="L2"
        samples=list(study.samples(cfg,grid,ess,pv,motor,dg))
        # The pinned scanner normally places IN1 at sbus[1]. Use the reviewed
        # drawing terminal while keeping the solver island anchored on L1.
        with patch.object(study.SC,"relay_points",return_value=relays):
            scan=study.SC.scan_mode(model,mode,samples)
            windows=pr.windows_for_mode(model,scan,ilmax,regime)
        vals=scan["F"][2:,:,:,0]
        missing=int((~np.isfinite(vals)).sum())
        audits.append(dict(state=state,regime=regime,live_buses=len(live),samples=len(samples),attempts=vals.size,
            missing=missing,rows=len(windows),active_relay_ids="|".join(sorted({w["relay"] for w in windows}))))
        for w in windows:
            lo,hi=w["lo"],w["hi"]
            if not math.isfinite(lo) or math.isnan(hi):
                status="input_or_measurement_missing"
            elif math.isinf(hi):
                status="one_sided_or_function_rule"
            elif lo==hi and w["note"] and not w["basis_hi"]:
                status="preset"
            else:
                status="nonempty" if lo<=hi else "empty"
            rows.append(dict(state=state,relay=w["relay"],bay=w["bay"],formula=w["formula"],function=w["function"],
                unit=w["unit"],lower=lo if math.isfinite(lo) else "",upper=hi if math.isfinite(hi) else "",
                status=status,mode_missing_faults=missing,load_basis=regime+"_annual_base_stress",
                basis_lower=w["basis_lo"],basis_upper=w["basis_hi"],note=w["note"]))
    assert len(audits)==4
    write("s7_all_functions.csv",rows)
    write("s7_all_functions_audit.csv",audits)


if __name__=="__main__":
    main()
