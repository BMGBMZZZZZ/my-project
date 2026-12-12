"""Prepare and optionally run isolated, full chronological AC series for either SOC candidate.
Default is an offline consistency check. --execute is required for a live PF session.
"""
from audit_core import *
import argparse,tempfile
sys.path.insert(0,str(W));import step5_native as s

def plan():
 profile,_=s.profiles()
 updates=index(rows(D/'soc_check_plan.csv'),'year hour');assert len(updates)==17520
 checks=[];plans={}
 for v,name in [('A','soc_check_A34.csv'),('B','soc_check_B65.csv')]:
  diff=index(rows(D/name),'series hour');tested=set()
  for y in Y:
   jobs=[];prev=.50;changes=0
   for row in profile[y]:
    k=y,str(row['hour']); a=updates[k]
    b=num(a,v+'_bess_mw');p=num(a,v+'_grid_mw');soc=num(a,v+'_soc_end')
    assert abs(prev-num(a,v+'_soc_start'))<1e-7 and .30-1e-7<=soc<=.95+1e-7
    assert abs(prev-soc-(b/.938 if b>0 else b*.938)/400)<1.01e-6 # difference of two SOC values rounded to six decimal places
    prev=soc
    u=dict(row,source_soc=soc,source_pcc_mw=p,GRID_35_MINE_p_mw=p)
    for n in s.BESS:u[n+'_p_mw']=b/4
    cols=[c for c in row if c.endswith('_p_mw')]
    assert len(cols)==18 and abs(sum(u[c]for c in cols))<2e-6 and p<=22.5-(.05 if v=='B'else 0)+1e-7
    if abs(p-row['source_pcc_mw'])>1e-7:
     changes+=1;tested.add(k)
     assert all(abs(num(diff[k],c)-u[c])<1e-7 for c in cols+['source_soc'])
    jobs.append(u)
   plans[v,y]=jobs
   for ev,mo in [('NONE','T4-M19'),*s.EVENTS.items()]:
    checks.append(dict(候选=v,年度=y,方式=mo,事故=ev,小时数=len(jobs),有功变更小时=changes,状态='输入已核，未执行原生潮流'))
  assert tested==diff.keys()
 assert len(checks)==44 and sum(x['小时数'] for x in checks)==385440
 return checks,plans
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--execute',choices=['A','B']);p.add_argument('--with-n1',action='store_true')
 opt=p.parse_args();c,plans=plan()
 print('verified 2 x 17520 hourly inputs, 44 possible series, 385440 points including contingencies',flush=True)
 if not opt.execute:
  tab('05_修正输入复验队列.csv',c)
  raise SystemExit(0)
 digest={str(a.relative_to(ROOT)):sha(a)for a in s.FILES}
 assert digest==js(W/'input_basis_base.json')['source']
 folder=D/'native_runs'/dt.datetime.now().strftime('%Y%m%d_%H%M%S_%f')
 folder.mkdir(exist_ok=False,parents=True);s.HERE=folder
 v=opt.execute
 s.put(folder/'inputs.json',dict(scenario=v,with_n1=opt.with_n1,source=digest,plan=sha(D/'soc_check_plan.csv')))
 os.environ['PATH']=str(s.PF)+os.pathsep+os.environ['PATH']
 os.environ['POWERFACTORY_HOME']=str(s.PF)
 sys.path.insert(0,str(s.PF/'Python'/f'{sys.version_info.major}.{sys.version_info.minor}'))
 with os.add_dll_directory(str(s.PF)):
  app,pf=s.engine(P(tempfile.mkdtemp(prefix='TR4_plan_')).resolve())
  s.activate(app);ctx=s.Context('pkg3',s.Interface(s.REPLAY),app)
  modes={r['mode_id']:r for r in ctx.read('modes.csv')}
  done=[]
  for one in sorted(c,key=lambda x:x['事故']!='NONE'):
   ev=one['事故'];y=one['年度']
   if one['候选']!=v or (ev!='NONE' and not opt.with_n1):continue
   tag=f'{v}_{y}_{ev}'
   s.run_series(ctx,pf,y,plans[v,y],modes[one['方式']],ev,tag,ev=='NONE')
   got=data(folder/(tag+'.csv'))
   assert len(got)==8760 and all(int(a['hour'])==i for i,a in enumerate(got))
   valid=[a for a in got if yes(a,'native_valid') and yes(a,'topology_allowed')]
   done.append(dict(job=tag,points=len(got),valid=len(valid),pcc_above_22p5=sum(num(a,'pcc_p_mw')>22.500001 for a in valid),reverse=sum(num(a,'pcc_p_mw')<-.001 for a in valid),loss_of_load=sum(num(a,'unsupplied_load_mw')>.00001 for a in valid),over_nameplate=sum(num(a,'branches_above_nameplate')>0 for a in valid)))
   s.put(folder/'report.json',done)
  assert all(sha(ROOT/name)==h for name,h in digest.items())
  assert len(done)==(22 if opt.with_n1 else 2) and all(x['valid']==8760 for x in done)
