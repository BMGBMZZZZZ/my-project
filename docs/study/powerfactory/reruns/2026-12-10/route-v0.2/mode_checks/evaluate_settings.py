"""Cross-apply study pickups to actual local CT measurements for a sample of the MS cases."""
import csv
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
S7 = HERE.parent / "scheme7"
LAYOUT = "drawing_5_2_7"
STATES = ("G01", "I01_2ESS", "I01_ES2")
RELAYS = ("FX1", "LF1", "ESS2", "BC10")


def read(path):
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def write(path, rows):
    with path.open("w",newline="",encoding="utf-8-sig") as f:
        w = csv.DictWriter(f,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def main():
    windows = {(r["state"],r["relay"]):r for r in read(S7/"windows.csv")
               if r["layout"]==LAYOUT and r["state"] in STATES and r["relay"] in RELAYS}
    measurements = [r for r in read(S7/"relay_measurements.csv") if r["layout"]==LAYOUT and r["fault_type"]=="2ph"]
    result = []
    for ms, from_state, to_state in [
        ("MS-01","I01_2ESS","I01_2ESS"),
        ("MS-02","G01","I01_2ESS"),
        ("MS-06","I01_2ESS","I01_ES2"),
        ("MS-07","I01_2ESS","G01"),
    ]:
        for relay in RELAYS:
            design = windows[from_state,relay]
            operating = windows[to_state,relay]
            candidate = math.ceil(float(design["lower_A"]))
            matching = [r for r in measurements if r["relay"]==relay and r["state"]==to_state and
                        r["fault_bus"]==operating["protected_end"]]
            controlling = min(matching,key=lambda r:float(r["i_A"]))
            weakest = float(controlling["i_A"])
            assert math.isclose(weakest, float(operating["min_current_A"]),rel_tol=1e-7)
            k_sen = weakest / candidate
            result.append(dict(ms=ms,from_state=from_state,to_state=to_state,relay=relay,formula=design["formula"],
                design_floor_a=design["lower_A"],design_ceiling_a=design["upper_A"],candidate_a=candidate,
                valid_in_design=int(design["samples_complete"]=="True" and candidate<=float(design["upper_A"])),
                evaluated_at=operating["protected_end"],samples=len(matching),weakest_sample=controlling["sample"],
                i_min_measured_a=weakest,local_vpp_on_weakest_pu=controlling["local_vpp_pu"],
                k_sen=k_sen,pickup_reached=int(k_sen>=1),sensitivity_1_5=int(k_sen>=1.5),
                covers_new_load_floor=int(candidate>=float(operating["lower_A"])),load_source=operating["ILmax_source"]))
    assert len(result)==16
    write(HERE/"s7_mismatch.csv",result)
    common=[]
    for relay in RELAYS:
        refs=[windows[state,relay] for state in STATES]
        lower=max(float(r["lower_A"]) for r in refs)
        upper=min(float(r["upper_A"]) for r in refs)
        allowed=all(r["samples_complete"]=="True" for r in refs) and math.ceil(lower)<=upper
        common.append(dict(relay=relay,formula=refs[0]["formula"],states="|".join(STATES),floor_a=lower,
                           ceiling_a=upper,full_sample_coverage=int(all(r["samples_complete"]=="True" for r in refs)),
                           common_integer_pickup_a=math.ceil(lower) if allowed else "",
                           infeasible_individual_states="|".join(r["state"] for r in refs if float(r["lower_A"])>float(r["upper_A"]))))
    write(HERE/"s7_common_windows.csv",common)


if __name__=="__main__":
    main()
