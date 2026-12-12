"""Same SOH before and after unplanned islanding. Perfect-foresight feasibility, no additional PV potential assumed."""
from audit_core import *
import numpy as np
from scipy.sparse import eye,diags,hstack,vstack
from scipy.optimize import linprog
def annual():
 p=data(D/'soc_check_plan.csv');out=[];allrows=[]
 for y in Y:
  r=[z for z in p if z['year']==y];N=len(r)
  assert N==8760
  take=lambda k:np.array([num(x,k)for x in r])
  essential=-take('load_imp_mw');load=essential-take('load_non_mw')
  p0=take('pv_mw');av=np.minimum(p0,102.4)
  # Net deficit positive = grid or storage discharge. Surplus = storage charge or curtail release.
  rem=load-av
  ident=eye(N);delta=ident-diags([np.ones(N-1)],[-1],shape=(N,N))
  rate=.95;pool=320;surviving=240
  e0=pool*.50
  # z = grid, curtailment, end energy. pv+grid+bess == demand.
  mult=np.where(rem>=0,1/rate,rate)
  link=hstack([-diags(mult),diags(mult),delta],format='csr')
  rhs=-rem*mult;rhs[0]+=e0
  gridmax=np.minimum(np.maximum(rem,0),22.45)
  # Preserve pre-fault policy: no grid charging, no battery-assisted export.
  cutmax=np.maximum(-rem,0)
  for trial,floor in [('essential30',.30),('all30p5',.305)]:
   low=np.full(N,pool*floor);low[-1]=e0
   res=linprog(np.r_[np.ones(N),.001*np.ones(N),.0000001*np.ones(N)],A_eq=link,b_eq=rhs,
     bounds=np.c_[np.r_[np.maximum(0,rem-100),np.maximum(0,-rem-100),low],np.r_[gridmax,cutmax,pool*.95*np.ones(N)]],method='highs')
   assert res.success,res.message
   grid,curt,end=np.split(res.x,3)
   start=np.r_[e0,end[:-1]];bess=rem-grid+curt;pv=av-curt
   assert max(abs(start-np.where(bess>0,bess/rate,bess*rate)-end))<1e-6
   assert max(abs(grid+pv+bess-load))<1e-7 and end[-1]>=e0-1e-7
   assert min(end)>=floor*pool-1e-6 and max(end)<=.95*pool+1e-6
   assert min(pv)>-1e-6 and max(pv)<=102.40001 and max(abs(bess))<=100.00001
   assert min(grid)>-1e-6 and max(grid)<22.450001 and all((grid<1e-6)|(bess>=-1e-6))
   row=dict(year=y,scenario=trial,reserve=floor,grid_MWh=float(grid.sum()),pv_reduction_MWh=float(sum(p0-pv)),bess_abs_peak_MW=float(max(abs(bess))),end_soc=float(end[-1]/pool),minimum_soc=float(min(end)/pool),pcc_schedule_peak=float(max(grid)))
   for k,loads in [('full',load),('essential',essential)]:
    demand=1.02*(loads[:-1]+loads[1:])
    required=.10+demand/(surviving*rate)
    margin=(start[:-1]/pool-required)*surviving*rate
    row[k+'_deficit_windows']=int(sum(margin< -1e-6))
    row[k+'_max_required_soc']=float(max(required))
    row[k+'_worst_h']=int(margin.argmin())
    row[k+'_min_ac_MWh']=float(min(margin))
    row[k+'_maximum_MW']=float(max(loads)*1.02)
   if trial=='all30p5':assert row['full_deficit_windows']==0
   assert row['essential_deficit_windows']==0
   out.append(row);print(row,flush=True)
   for h in range(N):
    allrows.append(dict(year=y,trial=trial,hour=h,load=load[h],essential=essential[h],pv=pv[h],bess=bess[h],grid=grid[h],start_SOC=start[h]/pool,end_SOC=end[h]/pool,
      full_2h_surplus_AC_MWh=(start[h]/pool-.1)*228-sum(load[h:h+2])*1.02 if h<N-1 else '',
      essential_2h_surplus_AC_MWh=(start[h]/pool-.1)*228-sum(essential[h:h+2])*1.02 if h<N-1 else ''))
 tab('01_寿命末期调度.csv',allrows);tab('01_寿命末期保供.csv',out)
if __name__=='__main__':annual()
