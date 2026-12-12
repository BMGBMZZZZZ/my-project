from audit_core import *
sys.path.insert(0,str(W))
import step5_native as n
profiles,_=n.profiles();p={s:{r['hour']:r for r in a}for s,a in profiles.items()}
loads=data(HAND/'build/load.csv');assert len(loads)==4
source=B/'pf_exports/T4/pkg3_hourly_bus.csv'
ref={(int(r['hour']),r['bus_id']):float(r['vm_pu']) for r in rows(source) if r['bus_id']in {x['bus'] for x in loads}}
assert len(ref)==17520
out=[]
for c in rows(D/'05_时序全工况.csv'):
 seq=c['序列'];prior=seq=='Y0001' and c['事件']=='NONE'
 t={a['load_id']:[] for a in loads}
 for f in c['依据'].split(' | '):
  for r in rows(ROOT/f):
   h=int(r['hour']);v=p[seq][h]
   for a in loads:
    name=a['load_id'];bus=a['bus'];u=ref[h,bus] if prior else num(r,bus+'_pu')
    if u<.01:continue
    load=-v[name+'_p_mw'];q=load*num(a,'q_rated_mvar')/num(a,'p_rated_mw')
    amps=math.hypot(load,q)*1000/(math.sqrt(3)*10*u)
    t[name].append((amps,h,u,load,q))
 for name,records in t.items():
  pickup=330 if 'IMP' in name else 770
  im,h,u,kp,kq=max(records,default=(0,None,None,None,None));lo=im*1.2*1.5/.95
  out.append(dict(口径='首年旧电压参照' if prior else c['口径'],序列=seq,事件=c['事件'],间隔=name,带电点=len(records),失压点=int(c['计划'])-len(records),控制小时=h,同时电压_pu=u,同时有功_MW=kp,同时无功_Mvar=kq,最大_A=im or '',下限_A=lo or '',原研究值_A=pickup,最小裕度_A=pickup-lo if im else '',裕度不足点=sum(i*1.8/.95>pickup for i,*_ in records),向上取整10A=math.ceil(lo/10)*10 if im else ''))
assert len(out)==268 and sum(a['带电点']+a['失压点'] for a in out)==4*193786
tab('07_馈线逐时复核.csv',out)
result=[]
for cat in dict.fromkeys(x['口径']for x in out):
 for load in t:
  part=[x for x in out if x['间隔']==load and x['口径']==cat]
  peak=max(part,key=lambda a:a['最大_A'] or 0)
  result.append({**peak,**{f:sum(x[f]for x in part)for f in ['带电点','失压点','裕度不足点']}})
  print(cat,load,peak['事件'],round(peak['下限_A'],4),result[-1]['裕度不足点'])
tab('07_馈线包络.csv',result)
