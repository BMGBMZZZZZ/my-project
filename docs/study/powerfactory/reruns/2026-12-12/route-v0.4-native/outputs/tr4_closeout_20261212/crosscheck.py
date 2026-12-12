"""Tie protection contacts to phase stresses, and check archived cross-sections and switching studies."""
from audit_core import *
powers=index(rows(D/'02_PF断面与SOC.csv'),'section_id')
q=OLD/'qcircle/matrix_native/exports'
fields='mode_id section_id event_id'
net=index(rows(q/'network.csv'),fields);sel=index(rows(q/'cases.csv'),fields)
lc=data(HAND/'build/load.csv')
stack=C.defaultdict(list)
for k,a in net.items():
 mo,sec,ev=k
 if not yes(sel[k],'topology_allowed')or sel[k]['circle_status']!='feasible':continue
 for ld in lc:
  n=ld['load_id'];u=num(a,ld['bus'])
  if u<.01:continue
  p=abs(num(powers[sec,],n+'_p_mw'))
  im=math.hypot(p,p*num(ld,'q_rated_mvar')/num(ld,'p_rated_mw'))*1000/(10*math.sqrt(3)*u)
  v=im*1.8/.95
  stack['首选'if yes(sel[k],'engine_adopted')else '其他可行拓扑',n].append((v,im,sec,mo,ev))
agg=[]
for (target,n),a in sorted(stack.items()):
 v,im,sec,mo,ev=max(a)
 agg.append(dict(范围=target,间隔=n,带电点=len(a),断面=sec,方式=mo,事故=ev,负荷峰值=im,下限=v,原值不足=sum(x[0]>(330 if 'IMPORTANT'in n else 770) for x in a),新值不足=sum(x[0]>(340 if 'IMPORTANT'in n else 790)for x in a)))
tab('07_断面馈线核对.csv',agg)
def nkey(a):
 return (a['mode'],a['section'],num(a,'pcs_limit')or num(a,'pcs_limit_pu'),num(a,'bess_count'),a.get('location',a.get('fault_location')),a['fault'],a['scenario'],a['relay'])
events={nkey(x):x for x in rows(D/'06_开断追踪有效版本.csv')if x['trace_switch_confirmed_s']}
ch=C.defaultdict(list)
for i,a in enumerate(rows(D/'06_开断量修订合并.csv'),2):
 ch[nkey(a)].append((i,a))
assert len(events)==180 and ch.keys()==events.keys(),(len(ch),len(events),list(events.keys()-ch.keys())[:1])
links=[]
for k,x in events.items():
 pack=ch[k];tm=num(x,'trace_switch_confirmed_s')
 assert len(pack)==6 and all(abs(num(a,'breaker_trace_interrupt_s')-tm)<1e-6 for _,a in pack)
 assert {(a['phase'],round(1000*(tm-num(a,'contact_time_s'))))for _,a in pack}==set(it.product('ABC',[0,20]))
 links.append(dict(**x,开断量合并表行号=' '.join(str(i)for i,_ in pack),断路器=pack[0][1]['breaker'],最大筛查Ib_kA=max(num(a,'ib_screening_upper_ka')for _,a in pack),带告警行数=sum(bool(num(a,'original_trace_warnings')or num(a,'pf_warning_count'))for _,a in pack)))
tab('08_动作与开断反查.csv',links)
old=data(B/'pf_exports/T4/pkg7_motor.csv');records=[]
for r in old:
 records.append(dict(断面=r['state_id'].split('-')[0],方式=r['mode_id'],模型='静态',电机=r['motor_id'],电压观测='起动端',最低电压=num(r,'vm_during_pu'),达到085=num(r,'vm_during_pu')>=.85,起动电流_kA=r['i_start_ka']))
for p in sorted((FU/'system_rms').glob('motor*.json')):
 r=js(p);minu=r['metrics']['all_station_voltage_min_pu']
 assert all(not a['rc'] for a in r['native_commands'])
 records.append(dict(断面=r['operating_point']['section'],方式=r['operating_point']['mode'],模型='动态'+r['controller'],电机=' '.join(r['motor_start']),电压观测='站级',最低电压=minu,达到085=minu>=.85,起动电流_kA=max(x['maximum_current_ka']for x in r['motor_start'].values()),末速最小值=min(x['tail_min_speed_pu']for x in r['motor_start'].values()),有告警命令=sum(bool(x['warnings'])for x in r['native_commands']),数据=p.name))
tab('08_电动机静态与动态.csv',records)
assert len(records)==20 and sum(r['达到085']for r in records[:16])==9
freq=data(A/'2026-12-11/route-v0.11-b1-frequency/t4/unplanned_frequency_comparison.csv')
base=next(num(x,'maximum_absolute_deviation_hz')for x in freq if x['mode']=='A1'and x['source']=='repeat')
for x in freq:
 assert yes(x,'solver_accepted') and x['section']=='Y0001_H7674'
 x['recomputed']=100*(1-num(x,'maximum_absolute_deviation_hz')/base)
 assert abs(num(x,'improvement_against_a1_percent')-x['recomputed'])<1e-6
tab('08_频偏同基准.csv',[{k:x[k] for k in 'source mode droop step_s section maximum_absolute_deviation_hz recomputed balance_motor_device_count balance_motor_pre_mw balance_motor_tail_mw meets_30_percent_target'.split()} for x in freq])
print(len(links),len(freq),[(r['范围'],r['间隔'],round(r['下限'],3),r['原值不足'],r['新值不足'])for r in agg])
