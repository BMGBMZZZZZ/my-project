"""Keep archived D2 equations, add nonlinear least squares starts only on non-convergence."""
from audit_core import *
os.environ["OPENBLAS_NUM_THREADS"]="1"
sys.path.insert(0,str(Z))
import s2_coordination as z
import numpy as np
import scipy.optimize as opt
from unittest.mock import patch
orig=opt.root
record=[]
def hybrid(fun,x,*args,**kw):
 a=orig(fun,x,*args,**kw)
 def norm(v):return float(np.max(np.abs(fun(v)[0::2]+1j*fun(v)[1::2])))
 if norm(a.x)<1e-4:return a
 log={'old_pu':norm(a.x)}
 best=a
 for label,start in [('hybr',a.x),('damped',x),('zero',x*0),('half',x*.5)]:
  b=opt.least_squares(fun,start,method='lm',ftol=1e-13,xtol=1e-13,gtol=1e-13,max_nfev=1800)
  if norm(b.x)<norm(best.x):best=b
  if norm(best.x)<1e-9:break
 log.update(new_pu=norm(best.x),last_start=label,ok=norm(best.x)<1e-4)
 record.append(log)
 return best
original=z.sc.SeqNet.solve
def cached(self,bus,kind='3ph',max_it=1200):
 if not hasattr(self,'_review'):self._review={}
 key=(bus,kind,z.sc.fault_y012(kind).tobytes())
 if key in self._review:return self._review[key]
 n=len(record)
 r=original(self,bus,kind,max_it)
 if len(record)>n:record[-1].update(bus=bus,kind=kind,sample=self.th['name'],fault_y_abs=float(abs(z.sc.fault_y012(kind)).max()))
 self._review[key]=r
 return r
z.HERE=D/'s2_refit';z.HERE.mkdir(exist_ok=True)
with patch.object(opt,"root",hybrid),patch.object(z.sc.SeqNet,"solve",cached):z.main()
if record:tab("07_S2求解残差.csv",record)
b="s2_coordination_boundary.csv"
keys='state side limit_pu location fault sample lower upper lower_setting_A'
base=index(rows(Z/b),keys);new=index(rows(z.HERE/b),keys)
assert len(base)==2574 and base.keys()==new.keys()
kept=[k for k in base if base[k]['status']!='numeric_gap']
assert all(new[k]['status']==base[k]['status'] for k in kept)
delta=max(abs(num(new[k],'Rf_boundary_ohm')-num(base[k],'Rf_boundary_ohm')) for k in kept)
p=data(z.HERE/'s2_coordination_summary.csv')
summary=dict(cases=len(new),prior_gaps=2574-len(kept),same_status=len(kept),max_delta_R=delta,retried=len(record),unresolved_solves=sum(not r['ok'] for r in record),max_residual=max([r['new_pu'] for r in record]or[0]),status=dict(C.Counter(r['status'] for r in new.values())),coverage=dict(C.Counter(r['coverage'] for r in p)),post_gaps=sum(num(r,'post_boundary_numeric_gaps')for r in new.values()),no_window=sum(not yes(r,'measured_window')for r in p))
print(summary);dump('s2_refit/result.json',summary)