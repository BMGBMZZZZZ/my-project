"""Join each static decision to the five-mode native cross-product. Keep all original inadmissible cases."""
from audit_core import *
q=OLD/'qcircle/matrix_native/exports'
fields='mode_id section_id event_id'
m=index(rows(q/'cases.csv'),fields)
n=index(rows(q/'network.csv'),fields)
e=index(rows(B/'pf_exports/T4/pkg2_cases.csv'),fields)
b=index(rows(q/'bess_power.csv'),fields+' source')
post=index((a for a in rows(HAND/'post_actions.csv')if a['step']=='1'),'mode_id event_id')
assert len(e)==5670 and m.keys()==n.keys()==e.keys()
v=C.Counter(key(r,fields) for r in rows(B/'pf_exports/T4/pkg2_violations.csv'))
bycase=C.defaultdict(list)
for r in rows(D/'04_方式逐场景.csv'):
 bycase[r['chosen_mode'],r['section'],r['event']].append(r['availability'])
assert set(bycase)<=set(m)
abc=C.Counter(r['section'] for r in rows(S/'abc_crosscheck.csv'))
trace=C.Counter((a['mode'],a['section'])for a in rows(D/'06_开断追踪有效版本.csv'))
scan=C.Counter((a['mode'],a['case'])for a in rows(Z/'t4_mode_scan.csv'))
print('inputs',len(m),len(b),len(v),sum(v.values()),len(bycase),scan.most_common(7),flush=True)
frows=[];agg=C.defaultdict(list)
for (mo,sec,ev),x in m.items():
 k=mo,sec,ev;y=n[k];z=e[k];old=post[mo,ev]
 assert yes(z,'converged')
 volts={c:num(y,c)for c in y if c.startswith(('BUS_NEW_35_','BUS_LOAD_35_','BUS_LOAD_10_')) and num(y,c)>.01}
 branches={c:num(y,c)for c in y if c.startswith(('LINE_','TR_')) and y[c]}
 assert abs(max(volts.values())-num(x,'peak_station_pu'))<1e-6
 tested=[b[k+(s,)]for s in ['BESS_A','BESS_B','BESS_C','BESS_D']if k+(s,)in b and b[k+(s,)]['p_mw']!='']
 assert all(abs(math.hypot(num(a,'p_mw'),num(a,'q_mvar'))-num(a,'s_mva'))<1e-5 for a in tested)
 ok=x['circle_status']=='feasible'
 lim=[name for name,val in branches.items() if val>(130 if ev!='NONE' and name.startswith('TR_MAIN') else 100)+1e-5]
 hot=[name for name,val in branches.items() if val>100+1e-5]
 err=[name for name,val in volts.items() if not (.9 if ev!='NONE' else (.93 if '_10_' in name else .97))<=val<=(1.1 if ev!='NONE' else 1.07)]
 a=dict(断面=sec,方式=mo,事故=ev,首选外网条件=' '.join(bycase.get(k,[])),原引擎采用=x['engine_adopted'],接线允许=x['topology_allowed'],交接动作表允许=old['allowed'],原越压测点=v[k],能力圆=x['circle_status'],实测最大MVA=x['worst_bess_s_mva'],带电主母线数=len(volts),最低pu=min(volts.values()),最高pu=max(volts.values()),越压=' '.join(err),最大支路=max(branches,key=branches.get),负载率_pct=max(branches.values()),超过额定=' '.join(hot),超过研究限=' '.join(lim),有功MW=x['grid_p_mw'],无功Mvar=x['grid_q_mvar'])
 frows.append(a)
for g,cond in [('全部',lambda a:True),('首选去重',lambda a:a['首选外网条件']),('可行组',lambda a:a['能力圆']=='feasible'),('原引擎采用',lambda a:a['原引擎采用']=='1')]:
 part=[a for a in frows if cond(a)]
 print(g,len(part),{f:sum(bool(a[f])for a in part) for f in ('越压','超过额定','超过研究限','原越压测点')},C.Counter((a['接线允许'],a['能力圆']) for a in part),sum(a['接线允许']!=a['交接动作表允许']for a in part))
tab('05_全矩阵比对.csv',frows)
link=[]
for i in rows(D/'04_方式逐场景.csv'):
 mo,sec,ev=i['chosen_mode'],i['section'],i['event']
 a=m[mo,sec,ev]; assert yes(a,'topology_allowed') and a['circle_status']=='feasible'
 same=mo[3:],sec
 link.append(dict(**i,native_file_line=list(m).index((mo,sec,ev))+2,adopted=a['engine_adopted'],peak_station_pu=a['peak_station_pu'],worst_bess_s_mva=a['worst_bess_s_mva'],K4_same_section_if_M21=abc[sec] if mo=='T4-M21' else 0,protection_same_mode_section=scan[same],trace_same_mode_section=trace[same]//6,match_scope='仅核对方式与断面，事故后拓扑和故障位置须另配对'))
tab('04_首选与PF映射.csv',link)
print('map',C.Counter(a['adopted'] for a in link),sum(a['protection_same_mode_section']>0 for a in link))
sc=list((OLD/'interlock').rglob('pkg4_sc.csv'))[0];old=B/'pf_exports/T4/pkg4_sc.csv'
sf='mode_id event_id bus_id fault_type case method generator_choice'
sa=index(rows(sc),sf);sb=index(rows(old),sf)
print('sc totals',len(sa),len(sb),len(sa.keys()-sb.keys()))
u=data(B/'pf_exports/T4/pkg7_motor.csv');g=data(B/'pf_exports/T4/pkg6_nose.csv')
print('motors',min(num(r,'vm_during_pu') for r in u),'nose',min(num(r,'load_scale_max')for r in g))
counts=[]
for gr in ('BUS_LOAD_10','BUS_LOAD_35','BUS_NEW_35','BUS_BESS_','BUS_PV_'):
 for fault in ('3psc','2psc','2pgf','spgf'):
  block=[r for r in sa.values() if r['case']=='max'and r['fault_type']==fault and r['bus_id'].startswith(gr) and not r['bus_id'].endswith('_LV') and r['method']=='IEC60909-2016']
  if not block:continue
  ik=max(block,key=lambda r:num(r,'ik_ka'));ip=max(block,key=lambda r:num(r,'ip_ka'))
  counts.append(dict(母线=gr,故障=fault,原生条数=len(block),ik_max_kA=ik['ik_ka'],ik位置=ik['bus_id'],ik方式=ik['mode_id'],ik事故=ik['event_id'],ip_max_kA=ip['ip_ka'],ip位置=ip['bus_id'],ip方式=ip['mode_id'],ip事故=ip['event_id'],ik超31_5=sum(num(r,'ik_ka')>31.5 for r in block),ip超80=sum(num(r,'ip_ka')>80 for r in block)))
tab('06_联锁后IEC.csv',counts)
print('peak',max(num(r,'ik_max_kA')for r in counts),max(num(r,'ip_max_kA')for r in counts))
summary=dict(cases=len(m),pf_keys=len(bycase),links=len(link),orig_violations=sum(v.values()),orig_keys=len(v),outliers=sum(x['能力圆']!='feasible'for x in frows),matched_mode_section=sum(bool(r['protection_same_mode_section'])for r in link),matched_trace=sum(bool(r['trace_same_mode_section'])for r in link),sc=len(sa),motor_cases=len(u),minimum_motor=min(num(r,'vm_during_pu') for r in u))
dump('matrix.json',summary)
