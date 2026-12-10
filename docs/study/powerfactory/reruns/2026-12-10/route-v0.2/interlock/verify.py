"""Validate the completed PF jobs and write paired gate and ATS summaries."""
import argparse
import csv
import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[2]
PREVIOUS = PROJECT / "outputs/tr4_t4_followup/run_20261210_142611_932075"
DOC = PROJECT / "TR4_T4_my-project/docs/study"
KEYS = ("mode_id","event_id","bus_id","case","fault_type","method")
TIE = "SW_TIE_LOAD_10"


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(name, rows):
    with (HERE/name).open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def signature(row, keys):
    return tuple(row[k] for k in keys)


def verify_job(folder):
    status = load(folder/"execution.json")
    assert status["return_code"] == 0 and status["source_intact"] and status["seat_released"]
    for name, value in status["outputs_sha256"].items():
        assert digest(folder/"exports"/name) == value
    return folder/"exports"


def verify(short, motor):
    new = verify_job(short)
    ats = verify_job(motor)
    old = PREVIOUS / "pkg4/exports"
    previous = load(PREVIOUS/"runs.json")["packages"]["pkg4"]
    for name in ("pkg4_envelope.csv","pkg4_run.json","pkg4_fault_evidence.jsonl"):
        assert digest(old/name) == previous["files"][name]
    choices_key = ("mode","event","case","choice")
    original, amended = [load(d/"pkg4_run.json") for d in (old,new)]
    states = [{signature(r,choices_key):r for r in run["choices"]} for run in (original,amended)]
    assert states[0].keys() == states[1].keys()
    assert original["methods"] == amended["methods"]
    assert original["converter_readback"] == amended["converter_readback"]
    assert original["synchronous_machine_effective_inputs"] == amended["synchronous_machine_effective_inputs"]
    assert amended["machine_settings_restored"] and amended["planned"] == amended["attempted"] == amended["solved"] == 5870
    assert amended["not_evaluated"] == 0
    amended_states = {}
    changes = []
    for k, r in states[1].items():
        pre = states[0][k]
        assert all(pre[key] == r[key] for key in ("out_of_service","iec_fault_buses","complete_fault_buses","generators"))
        assert not r["restoration_failures"]
        old_sw, sw = pre["switches"], r["switches"]
        diff = [key for key in sw if old_sw[key] != sw[key]]
        assert all(x in (TIE,"SW_TR_MAIN_I_LV","SW_TR_MAIN_II_LV") and sw[x]==0 for x in diff)
        assert not (sw[TIE] and sw["SW_TR_MAIN_I_LV"] and sw["SW_TR_MAIN_II_LV"])
        amended_states[k] = "|".join(diff) or "-"
        changes.append(dict(mode=k[0], event=k[1], case=k[2], choice=k[3], generators=r["generators"],
                            switched_open=amended_states[k], new_tie=sw[TIE],
                            new_incomer_I=sw["SW_TR_MAIN_I_LV"],new_incomer_II=sw["SW_TR_MAIN_II_LV"],
                            out_of_service=" ".join(r["out_of_service"])))
    save("interlock_states.csv", changes)
    groups = defaultdict(list)
    warnings = 0
    for line in (new/"pkg4_fault_evidence.jsonl").read_text(encoding="utf8").splitlines():
        row = json.loads(line)
        g = row["gate"]
        assert g["valid"] and g["rc"] == 0 and not g["errors"]
        if g["warnings"]:
            warnings += 1
            assert g["reviewed_boundary"] and g["repeat_gate"]["rc"] == 0 and g["repeat_gate"]["valid"]
            assert not g["repeat_gate"]["errors"] and math.isclose(row["ik_ka"],g["repeat_ka"]["ik_ka"],abs_tol=1e-9)
        groups[signature(row,KEYS)].append(row)
    envelope = [{signature(r,KEYS):r for r in read(d/"pkg4_envelope.csv")} for d in (old,new)]
    assert len(envelope[0]) == len(envelope[1]) == amended["envelope_keys"] == 5370
    assert envelope[0].keys() == envelope[1].keys() == groups.keys()
    assert sum(map(len,groups.values())) == 5870
    for key, members in groups.items():
        assert len({r["choice"] for r in members}) == len(members)
        reduce_values = min if key[3]=="min" else max
        for field in ("ik_ka","ip_ka","i3i0_ka"):
            nums = [r[field] for r in members]
            expected = "NA" if "NA" in nums else reduce_values(nums)
            value = envelope[1][key][field]
            assert value == "NA" if expected=="NA" else math.isclose(float(value), expected, abs_tol=1e-9, rel_tol=1e-10)
    criteria = read(DOC/"results/e4/T4/criteria_table.csv")
    adopted = defaultdict(list)
    for c in criteria:
        if c["order"]=="首选" and int(c["sections"])>0:
            adopted[c["mode"],c["event"]].append(c["availability"])
    limits = {r["config_key"]:float(r["upper"]) for r in read(DOC/"results/pf_handover/T4/limits.csv") if r["upper"]!="NA"}
    ik_limit, ip_limit = limits["short_circuit.ik_max_ka.10"], limits["short_circuit.ip_max_ka.10"]
    paired = []
    for key, row in envelope[1].items():
        mode,event,bus,case,fault,method = key
        if (case,fault,method)!=("max","3psc","IEC60909-2016") or not bus.startswith("BUS_LOAD_10_"):
            continue
        old_row = envelope[0][key]
        ik0,ik1,ip0,ip1 = (float(r[f]) for f in ("ik_ka","ip_ka") for r in (old_row,row))
        ops = sorted({amended_states[mode,event,case,x["choice"]] for x in groups[key]})
        paired.append(dict(mode=mode,event=event,bus=bus,selected_availability="|".join(adopted[mode,event]) or "-",
                           switched_open=" / ".join(ops),ik_before_ka=ik0,ik_after_ka=ik1,ik_margin_after_ka=ik_limit-ik1,
                           ip_before_ka=ip0,ip_after_ka=ip1,ip_margin_after_ka=ip_limit-ip1))
    assert len(paired)==78
    save("ten_kv_pairs.csv",paired)
    expected = {(s["section_id"],p,side) for s in read(DOC/"results/pf_handover/T4/sections.csv")
                if s["state"]=="G" for p in ("T4-M19","T4-M20") for side in ("I","II") if float(s["MOTOR_"+side+"_p_mw"])<0}
    motors = read(ats/"ats_locked_rotor.csv")
    assert len(motors) == len(expected) == 126
    assert {signature(r,("section","prefault_mode","receiving_section")) for r in motors} == expected
    def span(field):
        values = [float(r[field]) for r in motors]
        return [min(values),max(values)]
    modes = sorted(set(x["mode"] for x in paired))
    grouped = []
    for mode in modes:
        selected = [r for r in paired if r["mode"]==mode]
        grouped.append(dict(mode=mode, keys=len(selected), adopted_keys=sum(r["selected_availability"]!="-" for r in selected),
                            above_before=sum(r["ik_before_ka"]>ik_limit for r in selected),
                            above_after=sum(r["ik_after_ka"]>ik_limit for r in selected),
                            max_ik_before_ka=max(r["ik_before_ka"] for r in selected), max_ik_after_ka=max(r["ik_after_ka"] for r in selected),
                            max_ip_before_ka=max(r["ip_before_ka"] for r in selected), max_ip_after_ka=max(r["ip_after_ka"] for r in selected)))
    save("by_mode.csv",grouped)
    over = [r for r in paired if r["ik_before_ka"]>ik_limit]
    close = [r for r in paired if r["selected_availability"]!="-"]
    result = dict(short_circuit_run=short.name, ats_run=motor.name, original_points=5870, new_points=amended["solved"],
        envelopes=amended["envelope_keys"],verified_warning_repeats=warnings, ten_kv_keys=len(paired), selected_keys=len(close),
        selected_over_before=sum(r["ik_before_ka"]>ik_limit for r in close),selected_over_after=sum(r["ik_after_ka"]>ik_limit for r in close),
        selected_max_ik_change_ka=max(abs(r["ik_before_ka"]-r["ik_after_ka"]) for r in close),
        above_before=len(over),above_after=sum(r["ik_after_ka"]>ik_limit for r in paired),above_ip_after=sum(r["ip_after_ka"]>ip_limit for r in paired),
        old_excess_cases_new_ik_span=[min(r["ik_after_ka"] for r in over),max(r["ik_after_ka"] for r in over)],
        ats_count=len(motors),ats_v_pu=span("receiving_vm_locked_pu"),ats_tie_current_ka=span("native_switch_ka"),
        ats_motor_current_ka=span("locked_motor_ka"),surviving_transformer_loading_pct=span("healthy_transformer_loading_pct"),
        ats_max_current_check_ka=max(abs(float(r["native_switch_ka"])-float(r["tie_ka"])) for r in motors),
        above_1p210_ka=sum(float(r["native_switch_ka"])>1.210 for r in motors), below_0p85_pu=sum(float(r["receiving_vm_locked_pu"])<0.85 for r in motors),
        above_130_pct=sum(float(r["healthy_transformer_loading_pct"])>130 for r in motors), max_voltage_iteration_error=span("voltage_residual_pu")[-1])
    assert result["above_before"]==12 and result["above_after"]==0 and result["selected_over_before"]==0
    assert result["ats_max_current_check_ka"]<2e-4
    (HERE/"verification.json").write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n",encoding="utf8")
    print(json.dumps(result,ensure_ascii=False))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--short", required=True, type=Path)
    p.add_argument("--ats", required=True, type=Path)
    args = p.parse_args()
    verify(args.short,args.ats)
