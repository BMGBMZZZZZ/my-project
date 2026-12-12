from audit_core import *
def run():
 out={};pairs=data(OLD/'interlock/ten_kv_pairs.csv');assert len(index(pairs,'mode event bus'))==78
 out['interlock']=[sum(num(x,k)>31.5 for x in pairs) for k in ('ik_before_ka','ik_after_ka')]
 assert out['interlock']==[12,0]
 out['interlock_after_max']=max(num(x,'ik_after_ka')for x in pairs)
 motor=data(OLD/'k4_pf/motor_effect.csv');assert len(index(motor,'stage bus'))==8
 out['S006_errors_pct']=measures([100*(num(x,'native_static_pq_ka')/num(x,'python_k4_ka')-1) for x in motor])
 k4=data(S/'abc_crosscheck.csv');assert len(index(k4,'domain section bess_count location fault pcs_limit_pu negative_gain'))==1296
 assert all(yes(x,'valid') and yes(x,'reference_valid') and num(x,'kcl_and_boundary_residual_pu')<1e-7 and num(x,'fault_phase_delta_max_ka')<1e-7 for x in k4)
 compare=data(S/'abc_pf_model_comparison.csv');assert len(compare)==648
 out['native_match_by_fault']={k:{'total':len(a),'warnings':sum(num(x,'pf_warning_count')>0 for x in a),'max_abs_clean_kA':max((abs(num(x,'signed_pf_minus_abc_ka'))for x in a if not num(x,'pf_warning_count')),default=None)} for k in ('3PH','LL','LLG','LG') for a in [[x for x in compare if x['fault']==k]]}
 fa=data(S/'named_scheme_asymmetric_faults.csv');ct=data(S/'named_scheme_asymmetric_ct.csv')
 assert len(fa)==5040 and len(ct)==28416 and all(yes(r,'abc_solved') for r in fa+ct)
 out['named']={k:dict(points=len(a),ct=len(b),fault_error_A=max(num(z,'abs_error_ik_ka')for z in a)*1000,branch_error_A=max(num(z,'abs_error_branch_a')for z in b))for k in ('2','7') for a,b in [([x for x in fa if x['scheme']==k],[x for x in ct if x['scheme']==k])]}
 term=data(S/'branch_terminal_duties.csv');old=data(S/'branch_trace_duties.csv');new=data(R/'t4_earth/branch_trace_duties.csv')
 assert len(index(term,'mode section pcs_limit_pu bess_count breaker branch_side method event fault breaking_time_s'))==2112
 tk='mode section pcs_limit_pu bess_count event fault_location scenario relay breaker phase contact_time_s'
 obsolete=index([t for t in old if t['fault']=='LG'],tk);mapped=index(new,tk)
 assert len(mapped)==len(obsolete)==396 and all(r['fault']=='LLG' for r in new)
 def rekey(d):return {(*k[:-1],round(float(k[-1]),6)) for k in d}
 assert rekey(mapped)==rekey(obsolete)
 corrected=[dict(r,source='step6',source_line=i) for i,r in enumerate(old,2) if r['fault']!='LG']+[dict(r,source='t4_earth',source_line=i)for i,r in enumerate(new,2)]
 assert len(index(corrected,tk+' fault'))==1080
 tab('06_开断量修订合并.csv',corrected)
 tkey='mode section pcs_limit bess_count location fault scenario'
 traces=data(K/'t4_trace_verified.csv');sub=data(R/'t4_earth/corrected_ground_trace.csv')
 assert len(index(sub,tkey+' relay'))==588 and len(index(traces,tkey+' relay'))==942
 origin=index((r for r in traces if r['fault']=='LG'),tkey.replace('fault ','')+' relay')
 rep=index((r for r in sub if r['fault']=='LLG'),tkey.replace('fault ','')+' relay')
 assert origin.keys()==rep.keys() and all(abs(num(x,'trace_switch_confirmed_s')-num(rep[k],'trace_switch_confirmed_s'))<1e-6 for k,x in origin.items())
 common='mode section pcs_limit bess_count location fault scenario prefault_solved relay native_code warnings native_relay_s trace_switch_confirmed_s'.split()
 valid=[dict({k:x[k]for k in common},basis=label)for source,label in [(traces,'初版未错标'),(sub,'故障类型更正后')]for x in source if label!='初版未错标' or x['fault']!='LG']
 assert len(index(valid,tkey+' relay'))==1236 and len({key(r,tkey)for r in valid})==206
 tab('06_开断追踪有效版本.csv',valid)
 out['trace']={ft:{'cases':len(g)//6,'contact':sum(bool(r['trace_switch_confirmed_s'])for r in g),'warn_cases':len({key(t,tkey)for t in g if num(t,'warnings')})}for ft in ('3PH','LL','LLG','LG')for g in [[r for r in valid if r['fault']==ft]]}
 def close(a,b):assert math.isclose(float(a),float(b),abs_tol=1e-8,rel_tol=1e-8),(a,b)
 for i,r in enumerate(term,2):
  assert yes(r,'pf_valid');r.update(source='terminal',source_line=i)
  for t in (45,60):close(r[f'branch_screening_dc_{t}ms_ka'],math.sqrt(2)*num(r,'ikss_ka')*math.exp(-num(r,'breaking_time_s')*1000/t))
  close(r['branch_thermal_max_ka2s'],num(r,'ith_worst_both_directions_ka')**2*num(r,'final_interruption_assumed_s'))
 for r in corrected:
  assert yes(r,'pf_valid');initial,transient,contact,end=[float(r[k])for k in ('initial_ka','transient_ka','contact_time_s','breaker_trace_interrupt_s')]
  for t in (45,60):close(r[f'idc_screening_{t}ms_ka'],math.sqrt(2)*initial*math.exp(-contact*1000/t))
  close(r['ib_screening_upper_ka'],max(initial,transient) if contact<.12 else transient)
  heat=max(initial,transient)**2*end+initial**2*.045*(-math.expm1(-2*end/.045))
  close(r['thermal_screening_45ms_ka2s'],heat);close(r['ith_screening_45ms_ka'],math.sqrt(heat/end))
 envelopes=[]
 for kind,raw,fields in [('贴邻端子',term,'ib_ka ib_worst_both_directions_ka ip_ka ith_ka ith_worst_both_directions_ka branch_thermal_max_ka2s branch_screening_dc_45ms_ka branch_screening_dc_60ms_ka'),('开断时标',corrected,'ib_screening_upper_ka idc_screening_45ms_ka idc_screening_60ms_ka ith_screening_45ms_ka thermal_screening_45ms_ka2s')]:
  clean=[x for x in raw if num(x,'bess_count')==4 and num(x,'pf_warning_count')==num(x,'original_trace_warnings')==0]
  out[kind]=dict(total=len(raw),clean=len(clean),missing={f:sum(x[f]=='' for x in raw) for f in fields.split()})
  for name in ['全部']+sorted({r['breaker']for r in raw}):
   block=clean if name=='全部' else [r for r in clean if r['breaker']==name]
   for f in fields.split():
    populated=[x for x in block if x[f]!='']
    peak=max(populated,key=lambda x:float(x[f]),default={})
    envelopes.append(dict(范围=kind,设备=name,指标=f,无警四储能=len(block),原字段有值=len(populated),最大值=peak.get(f),控制设备=peak.get('breaker'),方式=peak.get('mode'),断面=peak.get('section'),故障=peak.get('fault'),数据源=peak.get('source'),原CSV行=peak.get('source_line')))
    if name=='全部':out[kind][f]=num(peak,f,None)
 tab('06_断路器包络.csv',envelopes)
 earth=data(R/'t4_earth/native_earth_points.csv');ew=data(L/'t4_earth_window/residual_windows.csv')
 assert len(earth)==7200 and len(ew)==144
 cols='mode method section limit neutral neutral_bus location fault rf_ohm'
 counter=C.Counter(key(r,cols)for r in earth);assert len(counter)==3600 and set(counter.values())=={2}
 out['earthing']={'rows':len(earth),'warning_rows':sum(num(r,'warnings')>0 for r in earth),'windows':len(ew)}
 tab('06_接地窗口.csv',ew)
 dump('step6.json',out);print(out)
if __name__=='__main__':run()
