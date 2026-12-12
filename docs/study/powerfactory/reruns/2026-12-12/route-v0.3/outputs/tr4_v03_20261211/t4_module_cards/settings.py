"""T4 protection setting windows using T1 paired CT and local voltage observations."""
from collections import defaultdict
import cmath
import csv
import hashlib
import json
import math
from pathlib import Path

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[2]
PR20=ROOT/"outputs/tr4_archive/TR4-PF-v0.11-2026-12-11/docs/study/powerfactory/reruns/2026-12-10/route-v0.2"
FEEDERS={"LOAD_I_IMPORTANT":"IMPORTANT","LOAD_I_GENERAL":"GENERAL"}
RELIABLE=1.2
SELF_START=1.5
RETURN=.95
MAIN_SENS=1.5
NEAR_SENS=1.3
REMOTE_SENS=1.2
COORD=1.1
CT_ERR=.05
VLOW=.40
NEG_VOLTAGES=(.06,.08)
DIFF_STUDY=150.
BIAS_SLOPE=.20
BACKUP_STUDY=860.
BACKUP_WITH_RESTORATION_BLOCK=570.
# Conservative phase-voltage bound. This bounds per-phase charging
# at up to 1.1 nominal line voltage with full neutral displacement.
CABLE_CHARGE_BOUND_A=1.1*35000*84.7536327e-6
STATION_CT_PRIMARY_A=1200.
INPUTS=[HERE/"t1_pf_faults.csv",HERE/"k4_island_feeders.csv",HERE/"k4_island_station_line.csv",
        PR20/"protection/feeder_load_max.csv",PR20/"station_lines/line_end_flows.csv"]


def read_rows(file):
    with file.open(encoding="utf-8-sig",newline="") as fp:
        return [dict(row,source=str(file.relative_to(ROOT)),source_line=i) for i,row in enumerate(csv.DictReader(fp),2)]


def write_rows(name,rows):
    cols=list(dict.fromkeys(key for record in rows for key in record))
    with (HERE/name).open("w",encoding="utf-8-sig",newline="") as fp:
        table=csv.DictWriter(fp,fieldnames=cols)
        table.writeheader()
        table.writerows(rows)


def number(value):
    try:
        x=float(value)
        return x if math.isfinite(x) else None
    except (ValueError,TypeError):
        return None


def measures(row,keys,required=True):
    values=[number(row.get(k)) for k in keys]
    if required and any(v is None for v in values):
        raise ValueError(f'Missing channels {keys} at {row["source"]}:{row["source_line"]}')
    return values


def pf_sample(row):
    return row["valid"]=="1" and row["ldf_valid"]=="1" and row["warnings"]=="0" and row["errors"]=="0"


def usable_pf(row):
    return pf_sample(row) and row["mode"] in ("M19","M20","M22","M23") and row["method"] in ("iec_min","iec_max")


def meta(row,origin,role):
    return dict(source=row["source"],source_line=row["source_line"],origin=origin,role=role,
                mode=row["mode"].removeprefix("T4-"),section=row["section"],bess_count=int(row["bess_count"]),
                pcs_limit=number(row.get("pcs_limit",row.get("pcs_limit_pu"))),fault=row["fault"],
                event=row.get("event","NONE"),location=row["location"],zone=row.get("zone","feeder"))


def island_role(row):
    if row["valid"]!="1":return "invalid"
    if row["neg_strategy"]=="suppress":return "noncompliant_neg_suppression"
    if row["prefault_pq_inside_nameplate"]!="1":return "inadmissible_prefault_sensitivity"
    if row["bess_count"]!="4":return "conditional_single_s_circle"
    if row["pcs_limit_pu"]=="1.1":return "conservative_1p1"
    return "base"


def pf_role(row):
    if usable_pf(row):return "base"
    if not pf_sample(row):return "native_invalid_or_warned"
    if row["mode"]=="M21":return "native_model_diagnostic"
    return "complete_method_diagnostic"


def feeder_limits(pf,k4,loads):
    cases=[]
    for origin,bank in (("PF",pf),("K4",k4)):
        for r in bank:
            if origin=="PF" and r["zone"]!="feeder":continue
            tag=r["location"] if origin=="PF" else next(f for f,n in FEEDERS.items() if n==r["feeder"])
            rec=meta(r,origin,pf_role(r) if origin=="PF" else island_role(r))
            rec["feeder"]=tag
            if origin=="K4":
                faulted,maximum,zero,u1,u2,umin,u0=measures(r,("feeder_i_min_faulted_ka","feeder_i_max_ka","feeder_i_3i0_ka",
                  "local_u1_pu","local_u2_pu","local_u_min_ll_pu","local_3u0_pu"),False)
            else:
                a,b,c,zero=measures(r,[tag+k for k in ("_iA_ka","_iB_ka","_iC_ka","_3i0_ka")],False)
                faulted=None if None in (a,b,c) else (a if r["fault"]=="LG" else min(a,b,c) if r["fault"]=="3PH" else min(b,c))
                maximum=None if None in (a,b,c) else max(a,b,c)
                u1,u2,u0,ab,bc,ca=measures(r,("LOAD10_I_u1_pu","LOAD10_I_u2_pu","LOAD10_I_u0_pu",
                                                     "LOAD10_I_uAB_pu","LOAD10_I_uBC_pu","LOAD10_I_uCA_pu"),False)
                umin=None if None in (ab,bc,ca) else min(ab,bc,ca)
                u0=3*u0 if u0 is not None else None
            rec.update(measured_i_min_faulted_a=1000*faulted if faulted is not None else None,
             measured_i_max_a=1000*maximum if maximum is not None else None,measured_3i0_a=1000*zero if zero is not None else None,
             local_u1_pu=u1,local_u2_pu=u2,local_u_min_ll_pu=umin,local_3u0_pu=u0,
             low_u_sens=VLOW/umin if umin else None,
             neg_u_sens_006=u2/NEG_VOLTAGES[0] if u2 is not None else None,
             neg_u_sens_008=u2/NEG_VOLTAGES[1] if u2 is not None else None,
             design_ll_upper_a=1000*faulted/MAIN_SENS if r["fault"]=="LL" and faulted is not None else None)
            cases.append(rec)
    settings={}
    windows=[]
    for tag in FEEDERS:
        source=max((r for r in loads if r["feeder"]==tag),key=lambda r:float(r["phase_current_a"]))
        iload=float(source["phase_current_a"])
        own=[r for r in cases if r["feeder"]==tag and r["design_ll_upper_a"] is not None]
        base_limits=[r for r in own if r["role"]=="base"]
        adopted=min(base_limits,key=lambda r:r["design_ll_upper_a"])
        lower_oc=RELIABLE*SELF_START/RETURN*iload
        lower_vcoc=RELIABLE/RETURN*iload
        high=adopted["design_ll_upper_a"]
        study_oc=math.ceil(lower_oc/10)*10
        study_vcoc=math.ceil(lower_vcoc/10)*10
        phase=[r for r in cases if r["feeder"]==tag and r["role"]=="base" and r["fault"] in ("3PH","LL","LLG")]
        vcoc_coverage=all((r["low_u_sens"] is not None and r["low_u_sens"]>=NEAR_SENS) or
                          (r["neg_u_sens_008"] is not None and r["neg_u_sens_008"]>=NEAR_SENS) or
                          r["local_u_min_ll_pu"]==0 for r in phase)
        principle="OC" if study_oc<=high else "VCOC"
        value=study_oc if principle=="OC" else study_vcoc
        pickup=value if value<=high and (principle=="OC" or vcoc_coverage) else None
        selected_lower=lower_oc if principle=="OC" else lower_vcoc
        load_coefficient=RELIABLE/RETURN*(SELF_START if principle=="OC" else 1.)
        for key in sorted({(r["mode"],r["bess_count"],r["origin"],r["role"],r["pcs_limit"]) for r in own},key=str):
            subset=[r for r in own if (r["mode"],r["bess_count"],r["origin"],r["role"],r["pcs_limit"])==key]
            weak=min(subset,key=lambda r:r["design_ll_upper_a"])
            windows.append(dict(weak,load_max_a=iload,load_source=source["source"],load_source_line=source["source_line"],
                                oc_lower_a=lower_oc,vcoc_lower_a=lower_vcoc,upper_a=weak["design_ll_upper_a"],
                                oc_window=int(lower_oc<=weak["design_ll_upper_a"]),vcoc_current_window=int(lower_vcoc<=weak["design_ll_upper_a"]),
                                selected_principle=principle,pickup_study_a=value,
                                selected_current_sensitivity=weak["measured_i_min_faulted_a"]/value,
                                selected_current_sens_pass=int(value<=weak["design_ll_upper_a"]),
                                sample_count=len(subset)))
        windows.append(dict(adopted,role="selected_base_intersection",load_max_a=iload,load_source=source["source"],load_source_line=source["source_line"],
                            oc_lower_a=lower_oc,vcoc_lower_a=lower_vcoc,upper_a=high,oc_window=int(lower_oc<=high),
                            vcoc_current_window=int(lower_vcoc<=high),selected_principle=principle,pickup_study_a=value,
                            selected_current_sensitivity=adopted["measured_i_min_faulted_a"]/value,
                            selected_current_sens_pass=int(value<=high),sample_count=len(base_limits)))
        settings[tag]=dict(principle=principle,pickup_a=pickup,study_pickup_a=value,
                          lower_a=selected_lower,upper_a=high,operating_load_limit_a=value/load_coefficient,
                          theoretical_admission_ceiling_a=high/load_coefficient,
                          min_current_sensitivity=adopted["measured_i_min_faulted_a"]/value,
                          weak_key={k:adopted[k] for k in ("mode","section","source","source_line","fault","origin","pcs_limit")},
                          zones={"1":{"pickup_a":pickup,"delay_s":.30},"2":{"pickup_a":pickup,"delay_s":.20,"failure_default":True}},
                          earth_function="3U0 alarm; directional selection requires branch C0 and CT measurements",
                          uv_threshold_pu=VLOW,negative_voltage_study_range_pu=list(NEG_VOLTAGES),vcoc_screen_pass=vcoc_coverage)
    return settings,windows,cases


def phasor(amps,angle):
    if amps is None:return None
    if amps<1e-9:return 0j
    return cmath.rect(1000*amps,math.radians(angle)) if angle is not None else None


def station_rows(pf,k4):
    results=[]
    for origin,bank in (("PF",pf),("K4",k4)):
        for r in bank:
            if origin=="PF" and r["zone"]=="feeder":continue
            row=meta(r,origin,pf_role(r) if origin=="PF" else island_role(r))
            row["fault_group"]="earth" if row["fault"]=="LG" else "phase"
            row["method"]=r.get("method","K4")
            read=[]
            for p in ("A" if row["fault"]=="3PH" else "ABC"):
                if origin=="PF":
                    ends=[phasor(*measures(r,("station_"+s+"_i"+p+"_ka","station_"+s+"_ang"+p+"_deg"),False)) for s in ("new","load")]
                else:
                    q=p.lower()
                    ends=[phasor(*measures(r,(s+"_end_i_"+q+"_ka",s+"_end_i_"+q+"_angle_deg"),False)) for s in ("new","load")]
                if None in ends:continue
                a,b=ends
                diff=abs(a+b)
                through=(abs(a)+abs(b))*.5
                # Complete/K4 contains line charging in its phase measurements.
                # IEC balanced outputs can omit it. Use the larger observed residual
                # or full charging bound upstream of the CT error sum.
                secure_id=max(diff,CABLE_CHARGE_BOUND_A) if row["zone"]=="external" and row["method"].startswith("iec") else diff
                var=CT_ERR*(abs(a)+abs(b))
                lower=max(0.,diff-var)
                upper=secure_id+var
                biased_external=max(DIFF_STUDY,BIAS_SLOPE*(1-CT_ERR)*through)
                biased_internal=max(DIFF_STUDY,BIAS_SLOPE*(1+CT_ERR)*through)
                read.append(dict(phase=p,new_end_a=abs(a),load_end_a=abs(b),new_angle_deg=math.degrees(cmath.phase(a)),
                                 load_angle_deg=math.degrees(cmath.phase(b)),ideal_diff_a=diff,restraint_half_sum_a=through,
                                 ext_diff_bound_a=upper,int_diff_floor_a=lower,ct_differential_error_a=var,
                                 biased_external_security=biased_external/max(upper,1e-9),
                                 biased_internal_sensitivity=lower/biased_internal))
                for key,val in read[-1].items():
                    if key!="phase":row[p+"_"+key]=val
            row["phasor_missing"]=int(len(read)!=(1 if row["fault"]=="3PH" else 3))
            if read:
                row.update(ideal_diff_a=max(q["ideal_diff_a"] for q in read),
                           ext_worst=max(read,key=lambda q:q["ext_diff_bound_a"])["phase"],
                           int_worst=max(read,key=lambda q:q["int_diff_floor_a"])["phase"],
                           external_diff_bound_a=max(q["ext_diff_bound_a"] for q in read),
                           internal_diff_floor_a=max(q["int_diff_floor_a"] for q in read),
                           new_end_max_a=max(q["new_end_a"] for q in read),
                           load_end_max_a=max(q["load_end_a"] for q in read),
                           worst_current_a=max(max(q["new_end_a"],q["load_end_a"]) for q in read),
                           biased_external_security=min(q["biased_external_security"] for q in read),
                           biased_internal_sensitivity=max(q["biased_internal_sensitivity"] for q in read))
            results.append(row)
    return results


def station_limits(rows,flows):
    valid=[r for r in rows if not r["phasor_missing"]]
    base=[r for r in valid if r["role"]=="base"]
    outer=[r for r in base if r["zone"]=="external"]
    windows=[]
    for group in ("phase","earth","all"):
        for depth in ("base","base_plus_1p1","base_plus_single","neg_suppression_diagnostic"):
            include={"base":("base",),"base_plus_1p1":("base","conservative_1p1"),
                     "base_plus_single":("base","conservative_1p1","conditional_single_s_circle"),
                     "neg_suppression_diagnostic":("noncompliant_neg_suppression",)}[depth]
            relevant=[r for r in valid if r["role"] in include and (group=="all" or r["fault_group"]==group)]
            if depth=="base_plus_single":
                relevant=[r for r in relevant if r["role"]!="conditional_single_s_circle" or r["bess_count"]==1]
            external=[r for r in relevant if r["zone"]=="external"]
            internal=[r for r in relevant if r["zone"]=="internal"]
            if not external or not internal:continue
            control=max(external,key=lambda r:r["external_diff_bound_a"])
            weak=min(internal,key=lambda r:r["internal_diff_floor_a"])
            secure=min(external,key=lambda r:r["biased_external_security"])
            sens=min(internal,key=lambda r:r["biased_internal_sensitivity"])
            lower=control["external_diff_bound_a"]*RELIABLE
            hi=weak["internal_diff_floor_a"]/MAIN_SENS
            windows.append(dict(domain=depth,fault_group=group,external_samples=len(external),internal_samples=len(internal),
                         ideal_max_external_a=max(r["ideal_diff_a"] for r in external),max_external_bound_a=control["external_diff_bound_a"],
                         control_source=control["source"],control_line=control["source_line"],
                         min_internal_floor_a=weak["internal_diff_floor_a"],weak_source=weak["source"],weak_line=weak["source_line"],
                         unrestrained_min_a=lower,unrestrained_max_a=hi,
                         constant_pickup_window=int(lower<=hi),study_pickup_a=DIFF_STUDY,study_restraint_slope=BIAS_SLOPE,
                         study_max_restraint_model="max(Istart, slope*Irest_half_sum)",
                         study_min_security_ratio=secure["biased_external_security"],study_min_sensitivity=sens["biased_internal_sensitivity"],
                         study_security_source=secure["source"],study_security_line=secure["source_line"],
                         study_sensitivity_source=sens["source"],study_sensitivity_line=sens["source_line"],
                         biased_pass=int(secure["biased_external_security"]>=RELIABLE and sens["biased_internal_sensitivity"]>=MAIN_SENS)))
    normal=max((r for r in flows if all(r.get(x)=="1" for x in ("in_service","dispatch_match","topology_allowed","engine_selected","ldf_valid"))),
                    key=lambda r:max(float(r["I1_kA"]),float(r["I2_kA"])))
    magnitude=max(float(normal["I1_kA"]),float(normal["I2_kA"]))*1000
    min_oc=magnitude*RELIABLE*SELF_START/RETURN
    min_67=magnitude*RELIABLE/RETURN
    back={}
    backup_rows=[]
    for side in ("new","load"):
        key=side+"_end_max_a"
        for mode in ("M19","M20","M21","M22","M23","base_all"):
            internal=[r for r in base if r["zone"]=="internal" and r["fault_group"]=="phase"
                      and (r["mode"]==mode or mode=="base_all")]
            if not internal:continue
            weak=min(internal,key=lambda r:r[key])
            hi=weak[key]/NEAR_SENS
            backup_rows.append(dict(side=side,mode=mode,rated_criterion="67 carry-load lower conditional on restoration blocking",
                  load_max_a=magnitude,load_source=normal["source"],load_line=normal["source_line"],
                  carrying_load_min_a=min_67,self_start_included_min_a=min_oc,
                  max_pickup_near_a=hi,max_pickup_remote_a=weak[key]/REMOTE_SENS,
                  weak_current_a=weak[key],weak_source=weak["source"],weak_line=weak["source_line"],
                  window_without_self_start=int(min_67<=hi),window_with_self_start=int(min_oc<=hi),
                  study_pickup_a=BACKUP_STUDY,blocked_restoration_sensitivity_pickup_a=BACKUP_WITH_RESTORATION_BLOCK,
                  phase_current_sensitivity=weak[key]/BACKUP_STUDY,
                  direction_assumption="forward into line; independent polarization/direction proof from relay trace",
                  notes="Protective grading and weak infeed checked independently"))
            if mode=="base_all":back[side]=(BACKUP_STUDY if min_oc<=BACKUP_STUDY<=hi else None)
    allw=next(r for r in windows if r["domain"]=="base" and r["fault_group"]=="all")
    allwhat=allw["biased_pass"]
    settings=dict(diff_pickup_a=DIFF_STUDY if allwhat else None,study_diff_pickup_a=DIFF_STUDY,diff_slope=BIAS_SLOPE,
                  diff_restraint="maximum of start and slope times half sum",
                  diff_start_delay_s=.03,current_ratio_primary_a=STATION_CT_PRIMARY_A,ct_secondary_a=1.,ct_error=CT_ERR,
                  ct_assumption="5P20 or performance-equivalent, rated burden; excludes saturation/remanence/synchronization error",
                  ct_highest_fault_max_a=max(r["worst_current_a"] for r in base),
                  backup_new_pickup_a=back["new"],backup_load_pickup_a=back["load"],study_backup_new_pickup_a=BACKUP_STUDY,
                  study_backup_load_pickup_a=BACKUP_STUDY,backup_delay_by_zone_s={"1":.90,"2":.60},
                  backup_with_restoration_block_sensitivity_a=BACKUP_WITH_RESTORATION_BLOCK,
                  supply_end_reversal_expected=True,upper_end_bus87b_delay_reference_s=.03,
                  weak_infeed="Both ends use 87L trip by exchange of local/remote currents. Transfer trip on valid channel. Weak-end 67 is not a substitute.")
    return settings,windows,backup_rows


def paired_feeder_coordination(pf,k4,settings):
    data=[]
    for orig,rows in (("PF",pf),("K4",k4)):
        for r in rows:
            if orig=="PF" and r["zone"]!="feeder":continue
            if r["fault"]=="LG":continue
            tag=r["location"] if orig=="PF" else next(f for f,n in FEEDERS.items() if n==r["feeder"])
            d=meta(r,orig,pf_role(r) if orig=="PF" else island_role(r))
            d["downstream"]=tag
            d["downstream_pickup_a"]=settings[tag]["study_pickup_a"]
            pset=d["downstream_pickup_a"]
            if orig=="PF":
                route=[("BC10","tie10_max_ka"),("TR_MAIN_II_LV","tr_II_lv_max_ka")] if r["mode"] in ("M22","M23") else [("TR_MAIN_I_LV","tr_I_lv_max_ka")]
                feeder=r[tag+"_max_ka"] if tag+"_max_ka" in r else None
            else:
                route=[("TR_MAIN_I_LV","tr_main_i_lv_i_max_ka")]
                feeder=r.get("feeder_i_max_ka")
            down=number(feeder)
            for upstream,attr in route:
                up=number(r.get(attr))
                # PF outputs blank on a disconnected current path. Keep it missing.
                proxy=None if not down or up is None else pset*up/down
                data.append(dict(d,upstream=upstream,downstream_fault_a=1000*down if down is not None else None,
                    upstream_fault_a=1000*up if up is not None else None,
                    same_sample_ratio=up/down if proxy is not None else None,
                    upstream_equiv_at_down_pickup_a=proxy,required_upstream_coord_threshold_proxy_a=COORD*proxy if proxy is not None else None,
                    evidence="screening projection from simultaneous CT currents; actual just-pickup scan required"))
    return data


def station_coordination(diff):
    data=[]
    for r in diff:
        if r["zone"]!="external" or r["phasor_missing"]:continue
        if r["location"] in ("NEW35","LOAD35"):
            primary=("87B_NEW35" if r["location"]=="NEW35" else "87B_LOAD35")
            reference_delay=(.03,.03)
            side=("load" if r["location"]=="NEW35" else "new")
            case="CT-external station bus fault"
        else:
            primary="TR_MAIN_"+r["location"].removeprefix("LOAD10_")+"_LV_or_bus_protection"
            reference_delay=(.90,.60)
            side="new"
            case="CT-external transformer downstream fault"
        for end in ("new","load"):
            iline=r[end+"_end_max_a"]
            data.append({**{k:r[k] for k in ("source","source_line","origin","role","mode","section","pcs_limit","fault","location","method")},
                "end":end,"line_ct_fault_a":iline,"downstream_protection":primary,
                "direction_scope":"remote forward may back up, dependent on sources" if end==side else "reverse on named typical feed path",
                "zone1_delay_grade_reference_margin_s":.90-reference_delay[0],
                "zone2_delay_grade_reference_margin_s":.60-reference_delay[1],
                "candidate_current_started":int(iline>=BACKUP_STUDY),
                "current_scope":"Measured same-fault line CT; timing assumes reference downstream action, no installed upstream setting",
                "case":case})
    return data


def main():
    pf,k4f,k4s,load,line=map(read_rows,INPUTS)
    settings,windows,cases=feeder_limits(pf,k4f,load)
    diff=station_rows(pf,k4s)
    station,diff_windows,backup=station_limits(diff,line)
    coord=paired_feeder_coordination(pf,k4f,settings)
    for name,rows in (("t2_feeder_windows.csv",windows),("t2_feeder_points.csv",cases),("t2_station_diff_points.csv",diff),
                      ("t2_station_diff_windows.csv",diff_windows),("t2_station_backup_windows.csv",backup),
                      ("t2_feeder_coordination_screen.csv",coord),("t2_station_coordination_screen.csv",station_coordination(diff))):
        write_rows(name,rows)
    assert len(pf)==1080 and len(k4f)==288 and len(k4s)==1008
    assert not [r for r in diff if r["role"]=="base" and r["phasor_missing"]]
    assert all(s["principle"]=="OC" and s["lower_a"]<=s["pickup_a"]<=s["upper_a"] for s in settings.values())
    assert station["ct_highest_fault_max_a"]<=20*station["current_ratio_primary_a"]
    payload=dict(feeders=settings,station=station,diff_windows=diff_windows,near_backup_sensitivity=NEAR_SENS,
                 remote_backup_sensitivity=REMOTE_SENS,coordination_factor=COORD,
                 source_sha256={str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in INPUTS})
    (HERE/"t2_settings.json").write_text(json.dumps(payload,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    display={k:(s["principle"],s["pickup_a"],s["upper_a"]) for k,s in settings.items()}
    print(display)
    for row in diff_windows:
        if row["domain"]=="base":
            print(row["fault_group"],"fixed A",row["unrestrained_min_a"],row["unrestrained_max_a"],
              "conditional bias",row["study_min_security_ratio"],row["study_min_sensitivity"])


if __name__=="__main__":
    main()
