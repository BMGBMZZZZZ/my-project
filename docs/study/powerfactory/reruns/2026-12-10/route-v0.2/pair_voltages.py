"""Pair short/sustained k4 voltages by physical scenario; keep missing clearing evidence explicit."""
import csv
from pathlib import Path

OUT=Path(__file__).resolve().parent
def main():
    with (OUT/"k4/faults.csv").open(encoding="utf-8-sig") as f:
        grouped={}
        for r in csv.DictReader(f):
            key=tuple(r[k] for k in ("section","fault_bus","fault","neg_strategy"))
            stages=grouped.setdefault(key,{})
            assert r["stage"] not in stages
            stages[r["stage"]]=r
    folder=OUT/"ride_through"
    folder.mkdir(exist_ok=True)
    with (folder/"voltage_pairs.csv").open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.writer(f)
        writer.writerow(["section","fault_bus","fault","negative_strategy","device_group","terminal_quantity",
                         "short_pu","sustained_pu","source_fault_state","protection_clear_s","time_margin_s","assessment"])
        for key,ss in grouped.items():
            assert set(ss)=={"short","sustained"}
            for device,field in (("BESS","bess_min_line_voltage_pu"),("PV","pv_min_line_voltage_pu")):
                volts=[float(ss[t][field]) for t in ("short","sustained")]
                assert all(v>=0 for v in volts)
                pv_off=device=="PV" and key[0]=="S006"
                writer.writerow([*key,device,"minimum line-line RMS at converter LV",*volts,
                                 "PV_fault_current_blocked" if pv_off else "modelled_in_service","","",
                                 "blocked_PV_terminal_only" if pv_off else "awaiting_curve_and_clearing_time"])
    assert len(grouped)==256
    print("256 scenario pairs, 512 device-group records")
if __name__=="__main__":
    main()
