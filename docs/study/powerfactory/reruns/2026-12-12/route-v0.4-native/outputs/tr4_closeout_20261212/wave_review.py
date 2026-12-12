from audit_core import *
def run():
 sys.path[:0]=[str(M),str(L/'s7_f2_resistance')]
 import evaluate as evaluator
 import summarize as rf
 out={}; matrix=data(M/'matrix.csv')
 axis='state mode event shaft_MW_per_LF inertia_s torque_exponent'
 expected=set(it.product(('I01_ES2','Iopen_ES2','I01_2ESS'),('A1','B1'),('FX1_3ph','FX1_2ph','LF2_3ph'),('0.0','0.5','1.0','1.5'),('1','3'),('0','2')))
 assert set(index(matrix,axis))==expected
 result={};extra=C.defaultdict(list);allrows=[]
 for n,source in [('E4基准',M/'native_cases.csv'),('单机直起',M/'direct_start.csv'),('10ms对照',M/'recheck_10ms.csv'),('参数敏感性',M/'sensitivity.csv'),('步长复核',F/'supply/s7_step_refinement.csv')]:
  records=data(source)
  assert len(index(records,'id'))==len(records)
  for x in records:
   retry=n=='步长复核';evaluator.HERE=F/'supply' if retry else M
   fn=F/'supply/retry_s7'/(x['id']+'.json') if retry else M/x['source']
   r=evaluator.evaluate(fn)
   assert r['quality']==x['quality'] and r['id']==x['id'],(r['id'],r['quality'],x['quality'])
   valid=r['quality']=='有效'
   for k in ('max_all_joint_s','min_tail_speed_pu','pcs_trip','dip_pct','max_bus_pu'):
    if k in x and x[k]!='':assert abs(float(x[k])-float(r[k]))<1e-6,(r['id'],k)
   gate=valid and (r['dip_pct']<=15 if n=='单机直起' else r['max_all_joint_s']<.4 and not r['pcs_trip'] and (r['min_tail_speed_pu'] is None or r['min_tail_speed_pu']>=.9))
   row=dict(批次=n,编号=r['id'],状态=r['state'],控制=r['mode'],事件=r['event'],单机轴功率MW=r['shaft_MW_per_LF'],质量=r['quality'],原判据='满足' if gate else '不满足' if valid else '证据不足',末速pu=r.get('min_tail_speed_pu'),复压过流最大重叠s=r.get('max_all_joint_s'),变频中断=r.get('vfd_interruption') if valid else None,压降pct=r.get('dip_pct'),步长ms=r['step_ms'],源文件=fn.relative_to(ROOT).as_posix())
   allrows.append(row)
   if n=='E4基准':result[r['id']]=row
   if retry:extra[x['parent_case']].append(row)
  print(n,len(records),flush=True)
 assert len(result)==208 and len(extra)==11 and len(allrows)==298
 tab('08_再加速与对照298.csv',allrows)
 adjud=[]
 for x in matrix:
  name=x['id']; reuse=yes(x,'same_no_motor_run');unpowered=x['quality']=='故障点失电'
  p=result.get(name);tr=extra.get(name,[])
  if unpowered:res='故障前无源'
  elif reuse:res='无直起电机复用'
  else:
   assert p is not None
   if p['原判据']=='满足':
    res='原步长满足，对照敏感' if any(z['原判据']!='满足' for z in tr) else '原步长满足'
   elif len(tr)==2 and all(z['原判据']=='满足' for z in tr):res='双步长补证'
   else:res='证据不足'
  adjud.append({**{k:x[k]for k in axis.split()},'源算例':name,'原质量':x['quality'],'复核':res,'对照数量':len(tr),'有效证据中变频中断':any(z['变频中断'] for z in ([p]if p else [])+tr if z['质量']=='有效') if res in ('原步长满足','原步长满足，对照敏感','双步长补证') else ''})
 tab('08_再加速288组合.csv',adjud)
 out['E4']=C.Counter(r['复核']for r in adjud)
 out['base_quality']=C.Counter(p['质量']for p in result.values())
 out['valid_motor']=sum(1 for r in adjud if r['复核'] in ('原步长满足','原步长满足，对照敏感','双步长补证') and float(r['shaft_MW_per_LF'])>0)
 out['vfd_interrupted']=sum(bool(a['有效证据中变频中断'])for a in adjud)
 out['step_control']=C.Counter(x['质量'] for x in allrows if x['批次']=='10ms对照')
 out['starts']=[x for x in allrows if x['批次']=='单机直起']
 dump('wave_E4.json',out)
 base=data(L/'s7_f2_resistance/resistance_sweep.csv')
 actual=rf.rows();assert len(actual)==len(base)==78
 original={x['record']:x for x in base}
 for r in actual:
  x=original[r['record']]
  assert x['status']==r['status'] and r['cap_ok'] and abs(float(x['ESS2_faulted_peak_A'])-r['ESS2_faulted_peak_A'])<1e-6
  t=r.get('open_ms')
  r['review_2s']='观察窗内未分位' if t is None else ('分位超过2s' if t>2000 else ('原判据满足且2s内分位' if r['status']=='pass' else '恢复或开断判据不满足'))
  r['observation_from_fault_s']=r['simulation_end_s']-.5
 tab('08_F2电阻逐次判读.csv',actual)
 out['resistance_status']=C.Counter(x['status']for x in actual)
 out['resistance_2s']=C.Counter(x['review_2s']for x in actual)
 out['rf_max_A']=max(x['ESS2_faulted_peak_A'] for x in actual)
 out['rf_records_not_open_short']=sum(1 for r in actual if r['open_ms']==None and r['observation_from_fault_s']<2)
 for d in (H/'audit',H/'audit/fine_step'):
  summ=data(d/'before_after_summary.csv');assert len(summ)==4 and all(yes(r,'passed')for r in summ)
  corrected=[r for r in rows(d/'fault_phase_samples.csv') if r['run']=='corrected']
  for r in summ:
   peak=max(max(float(x['ES2_'+p+'_A'])for p in 'ABC')for x in corrected if x['case']==r['case'])
   assert peak<604.84314 and abs(peak-num(r,'whole_fault_max_new_A'))<1e-5
  out[d.name+'_samples']=len(corrected)
 dump('wave.json',out)
 print({k:v for k,v in out.items() if k!='starts'})
if __name__=='__main__':run()
