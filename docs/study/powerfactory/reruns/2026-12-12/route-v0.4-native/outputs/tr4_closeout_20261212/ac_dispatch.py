"""Offline M19 reverse-flow AC screening: balanced source feeders, healthy 10 kV side at stored voltage."""
from audit_core import *
import numpy as np
def rev():
 sys.path.insert(0,str(W));import step5_native as s
 prof,_=s.profiles()
 power={y:{r['hour']:r for r in prof[y]}for y in Y}
 records=[];hot=[]
 for case in rows(D/'05_时序全工况.csv'):
  if case['口径']!='年度N-1':continue
  for path in case['依据'].split(' | '):
   for a in rows(ROOT/path):
    if num(a,'branches_above_nameplate'):
     assert a['worst_branch'].startswith('TR_MAIN') and num(a,'branches_above_nameplate')==1
     hot.append(a)
    if num(a,'pcc_p_mw')<-.001:
     assert a['mode']=='T4-M19' and a['event'].startswith('BUSFAULT_BUS_LOAD_10')
     records.append(a)
 print(len(records),len(hot),flush=True)
 assert len(records)==31164 and len(hot)==10040
 # Test threshold reduction while holding current proportional to demand. Do not infer duration.
 ov=[]
 for (y,e),block in it.groupby(hot,key=lambda x:(x['series'],x['event'])):
  a=list(block);worst=max(a,key=lambda x:num(x,'max_branch_load_pct'));t=num(worst,'max_branch_load_pct')
  ov.append(dict(序列=y,事件=e,主变=worst['worst_branch'],控制时刻=worst['hour'],高于100=len(a),高于105=sum(num(x,'max_branch_load_pct')>105 for x in a),高于110=sum(num(x,'max_branch_load_pct')>110 for x in a),峰值_pct=t,回到额定所需降流_pct=100-10000/t,同时PCC_MW=worst['pcc_p_mw']))
 tab('05_单主变降流筛查.csv',ov)
 tra={x['tr_id']:x for x in rows(HAND/'build/transformer.csv')}
 line={x['line_id']:x for x in rows(HAND/'build/line.csv')}
 def tz(k):
  d=tra['TR_'+k];r=num(d,'ukr_percent');return complex(r,math.sqrt(num(d,'uk_percent')**2-r*r))/100/num(d,'sn_mva')
 def lz(k):
  d=line['LINE_'+k];l=num(d,'length_km')
  return complex(num(d,'r_ohm_per_km'),num(d,'x_ohm_per_km'))*l/1225,1j*num(d,'b1_us_per_km')*1e-6*1225*l/2
 zm=tz('MAIN_I');zb=tz('BESS_A');zp=tz('PV_A')
 zl,yl=lz('STATION_I');zbl,yb=lz('BESS_A');zpl,yp=lz('PV_A')
 load={x['load_id']:num(x,'q_rated_mvar')/num(x,'p_rated_mw')for x in rows(HAND/'build/load.csv')}
 load.update({x['motor_id']:math.tan(math.acos(num(x,'cos_phi'))) for x in rows(HAND/'build/motor.csv')})
 def get(a):
  y,e,h=a['series'],a['event'],int(a['hour']);x=power[y][h];side='II' if e.endswith('_I') else 'I'
  sl=-sum(x[k+'_p_mw']*complex(1,load[k]) for k in ('LOAD_'+side+'_IMPORTANT','LOAD_'+side+'_GENERAL','MOTOR_'+side))
  u=num(a,'BUS_LOAD_10_'+side+'_pu')
  return x['PV_A_p_mw']*4,x['BESS_A_p_mw']*4,sl+zm*abs(sl/u)**2
 vals=np.array(list(map(get,records)))
 pv0,b0,demand=vals[:,0].real,vals[:,1].real,vals[:,2]
 def calc(pv,b,q):
  # V in pu on 1 MVA. Injection counted positive toward PCC. Four identical branches per technology.
  vs=vb=vp=hb=hp=np.ones_like(b,dtype=complex)
  for i in range(15):
   ib=((b+1j*q)/4/vb).conjugate();ip=(pv/4/vp).conjugate()
   lb=ib-hb*yb;lp=ip-hp*yp
   ist=4*(lb+lp-(yb+yp)*vs)-2*yl*vs
   vn=1+zl*ist/2
   err=np.max(abs(vs-vn));vs=vn
   hb=vs+zbl*lb;hp=vs+zpl*lp
   vb=hb+zb*ib;vp=hp+zp*ip
   if i>=6 and err<1e-12:break
  assert err<1e-10
  return demand-(ist-2*yl).conjugate(),abs(vs),np.maximum(abs(ib)/25.7,abs(ip)/28)*100
 ref=index(rows(W/'reverse_dispatch/results.csv'),'series event hour')
 refs=[];pv=pv0.copy();b=b0.copy();q=0*b
 for j,a in enumerate(records):
  k=key(a,'series event hour')
  if k in ref:
   x=ref[k];pv[j]-=num(x,'pv_cut_mw');b[j]-=num(x,'bess_p_reduction_mw');q[j]=num(x,'bess_q_mvar');refs.append((j,x))
 assert len(refs)==12
 ptest,utest,rate=calc(pv,b,q)
 ret=[]
 for j,x in refs:
  ret.append(dict(year=x['series'],event=x['event'],hour=x['hour'],PF_MW=x['pcc_p_mw'],PF_Mvar=x['pcc_q_mvar'],AC_MW=ptest[j].real,AC_Mvar=ptest[j].imag,delta_P_MW=ptest[j].real-num(x,'pcc_p_mw'),delta_Q_Mvar=ptest[j].imag-num(x,'pcc_q_mvar')))
 tab('05_再调度同指令对照.csv',ret)
 print(ret[:3],flush=True)
 # Conservatively respect nameplate of PV as well as the original per-unit BESS cap.
 red=np.maximum(np.array([.5-num(a,'pcc_p_mw')for a in records]),pv0-102.4)
 q=0*b
 for i in range(10):
  b=b0-np.minimum(red,np.maximum(0,b0))
  pv=pv0-(red-(b0-b))
  qcap=np.minimum(20.16,np.sqrt(100.8**2-b**2))
  pcc,u,rate=calc(pv,b,q)
  if i<9:
   red=np.clip(red+.5-pcc.real,np.maximum(0,pv0-102.4),np.maximum(0,b0)+pv0)
   q=np.clip(q+pcc.imag-.1,0,qcap)
 ok=(abs(pcc.real-.5)<.002)&(abs(pcc.imag-.1)<.002)
 assert np.min(pv)>-1e-6 and np.max(pv)<102.4001 and np.all(q<=qcap+.0001)
 info=dict(total=len(pcc),target_met=int(sum(ok)),reduce_bess_only=int(sum(abs(pv0-pv)<1e-6)),PV_gt_nominal_before=int(sum(pv0>102.40001)),max_PV_cut=float(max(pv0-pv)),max_BESS_drop=float(max(b0-b)),max_Q=float(max(q)),max_source_tx_current_pct=float(max(rate)),new_voltage=measures(list(u)),P=measures(list(pcc.real)),Q=measures(list(pcc.imag)),controls=len(ret),max_delta_p=max(abs(x['delta_P_MW'])for x in ret),max_delta_q=max(abs(x['delta_Q_Mvar'])for x in ret),overload_above110=sum(x['高于110']for x in ov),overload_derate_pct=max(x['回到额定所需降流_pct']for x in ov))
 dump('ac_dispatch.json',info);print(info)
 tab('05_反送逐点离线筛查.csv',[dict(年度=a['series'],事件=a['event'],小时=a['hour'],PF原进口_MW=a['pcc_p_mw'],PF原进口_Mvar=a['pcc_q_mvar'],失电_MW=a['unsupplied_load_mw'],原光伏_MW=round(pv0[j],6),原储能_MW=round(b0[j],6),减放_MW=round(b0[j]-b[j],6),限光_MW=round(pv0[j]-pv[j],6),储能发无功_Mvar=round(q[j],6),离线进口_MW=round(pcc[j].real,6),离线进口_Mvar=round(pcc[j].imag,6),新能源母线_pu=round(u[j],8),达到计算目标=bool(ok[j]),同点PF已复验=key(a,'series event hour') in ref)for j,a in enumerate(records)])
if __name__=='__main__':rev()