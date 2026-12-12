from audit_core import *
def run():
 tan=math.tan(math.acos(.95)); main=[f'BUS_{h}_{s}_pu' for h in ('NEW_35','LOAD_35','LOAD_10') for s in ('I','II')]
 motors=data(U/"source/TR4_load_8760_v0_2.csv")
 curves=data(U/'input/p_curves.csv')
 events=[q['event_id'] for q in rows(HAND/'contingencies.csv') if q['set']=='formal' and q['event_id']!='NONE']
 assert len(events)==10
 allowed={(r['mode_id'],r['event_id'])for r in rows(HAND/'post_actions.csv') if r['allowed']=='1'}
 preferred={(r['availability'],r['event']):r['mode'] for r in rows(FU/'e4/e4/T4/criteria_table.csv')}
 files=[];roll=[];areas=[];warn=[];keys=set()
 y1=A/'2026-12-10/route-v0.11/d4_cap_rule/annual_strict.csv'
 first=js(W/'input_basis_base.json')
 for name,h in first['source'].items():assert sha(ROOT/name)==h
 assert sha(ROOT/next(k for k in first['source'] if k.endswith('.pfd')))==js(y1.parent/'annual_strict_verification.json')['source_pfd_sha256']
 def scan(gr,series,event,pieces,start,end):
  rev=[];cap=[];lost=[];bess=[];qp=[];qa=[];un=[];v=[];times=[];nm=[];b=[];p=[];q=[];u=[];count=C.Counter();nwarn=set();nerr=set();modes=set();nearly=0;origins=[]
  initial=series=='Y0001' and event=='NONE';annual=series in Y
  for f in pieces:
   files.append(f);origins.append(f.relative_to(ROOT).as_posix());beg=len(times)
   if gr=='年度N-1':
    d=js(f.with_suffix('.json'))
    assert d['series']==series and d['event']==event and d['code']==d['n_errors']==d['n_warnings']==0 and d['outputs']==f.name
    assert d['n_native_rows']==d['last']-d['first']+1==2190 and d['first']==beg
   elif not initial:
    issue=f.with_suffix('.issues.jsonl')
    for line in issue.read_text('utf8').splitlines():
     if not line:continue
     e=json.loads(line)
     if e['warnings']:nwarn.add(e['hour'])
     if e['errors']:nerr.add(e['hour'])
   for r in rows(f):
    i=int(r['hour']);t=r['timestamp']
    assert i==start+len(times) and (series,event,i) not in keys,(series,event,i)
    keys.add((series,event,i));times.append(i)
    expected=dt.datetime(2026,1,1)+dt.timedelta(hours=i)
    assert dt.datetime.fromisoformat(t)==expected,(f.name,t,i)
    mode='T4-M19' if initial else r['mode'];modes.add(mode)
    assert (mode,event) in allowed,(f,mode,event)
    if annual:assert mode==preferred['BOTH',event],(mode,preferred['BOTH',event])
    if not initial:
     assert (r['series'],r['event'])==(series,event) and yes(r,'native_valid') and yes(r,'topology_allowed')
     if gr!='年度N-1':assert abs(float(r['source_soc'])-float(curves[i][series+'__SOC']))<1e-7
     live=[(k,float(r[k]))for k in main if r[k]!='' and float(r[k])>.01]
     low,high=measures([a for k,a in live]);u.append((low,high))
     assert len(live)+int(r['dead_main'])==6 and max(abs(low-float(r['min_main_pu'])),abs(high-float(r['max_main_pu'])))<1e-5,(f,i,live)
     for k,a in live:
      assert math.isfinite(a)
      lim=(.9,1.10) if event!='NONE' or not annual else (.93 if '_10_' in k else .97,1.07)
      if not lim[0]-1e-6<=a<=lim[1]+1e-6:v.append(i)
     lm=float(r['max_branch_load_pct']); b.append(lm)
     if num(r,'overloaded_branches') or num(r,'low_main_count') or num(r,'high_main_count'): cap.append(i)
     if num(r,'branches_above_nameplate')>0:nm.append(i)
     loss=float(r['unsupplied_load_mw']);un.append(loss)
     if loss>1e-5:lost.append(i)
     should=-(num(curves[i],series+'__P_LOAD_IMP')+num(curves[i],series+'__P_LOAD_NON'))/2 if event.startswith('BUSFAULT_BUS_LOAD_10_') else 0
     if event.startswith('BUSFAULT_BUS_LOAD_10_'):
      unit=1 if event.endswith('_I') else 2
      should+=(float(motors[i][f'P_motor_{unit}_kw'])-float(motors[i][f'P_motor_{3-unit}_kw']))/2000
     assert abs(loss-should)<1e-4,(series,event,i,loss,should)
     if num(r,'bess_over_s_count') or num(r,'diesel_over_s_count') or num(r,'diesel_over_p_count'):bess.append(i)
    else:assert r['final_rc']=='0'
    if r['pcc_p_mw']!='':
     px,qx=float(r['pcc_p_mw']),float(r['pcc_q_mvar']);assert math.isfinite(px+qx)
     p.append(px);q.append(qx)
     if px<-.001:rev.append(i)
     if qx<0:qp.append(i)
     if qx>abs(px)*tan+.01:qa.append(i)
     assert (qx<0)==yes(r,'reverse_q' if initial else 'pcc_reverse_q') and (qx>abs(px)*tan+.01)==yes(r,'absorption_excess' if initial else 'pcc_absorption_excess'),(f,i,px,qx)
     nearly+=int(0<px<.1)
   if gr=='年度N-1':assert len(times)-beg==2190
  assert times==list(range(start,end)) and not nerr
  if not annual:assert modes==({'T4-M19','T4-M21'} if gr=='离网与恢复' and 'CURT' not in series else {'T4-M21'})
  for typ,vals in [('失电',lost),('有功反送',rev),('无功反送',qp),('无功吸收越限',qa),('超过铭牌',nm),('越工程边界',cap),('源额定越限',bess),('站级电压越限',sorted(set(v)))]:
   if vals:
    blocks=[list(z) for _,z in it.groupby(vals,key=lambda i,j=it.count():i-next(j))]
    m=max(blocks,key=len)
    areas.append(dict(口径=gr,序列=series,事件=event,类型=typ,点数=len(vals),区间数=len(blocks),最长连续=len(m),最长起点=m[0],最长终点=m[-1]))
  roll.append(dict(口径=gr,序列=series,事件=event,方式=' '.join(sorted(modes)),计划=end-start,有效=len(times),首小时=start,末小时=end-1,告警小时=len(nwarn) if not initial else '',带电主母线最低_pu=min(a for a,z in u) if u else '',带电主母线最高_pu=max(z for a,z in u)if u else '',站级电压越限=len(set(v)) if not initial else '',支路与电压越研究限值=len(cap) if not initial else '',超过铭牌=len(nm) if not initial else '',最高支路负载率_pct=max(b) if b else '',负荷失电=len(lost) if not initial else '',最大失电_MW=max(un) if un else '',P反送=len(rev),Q反送=len(qp),Q吸收越限=len(qa),P最小_MW=min(p) if p else '',Q最小_Mvar=min(q)if q else '',近零正进口=nearly,电源越额定=len(bess)if not initial else '',依据=' | '.join(origins)))
 scan('正常并网','Y0001','NONE',[y1],0,8760)
 scan('正常并网','Y0010','NONE',[W/'base_Y0010.csv'],0,8760)
 windows={f'ISL_{when}_{year}':(b,b+25)for year in Y for when,b in [('NIGHT',354),('DAY',6462)]}
 for k,(a,z) in {**windows,'ISL_DAY_CURT_Y0001':(6467,6473)}.items():scan('离网与恢复',k,'NONE',[W/f'base_{k}.csv'],a,z)
 for year,ev in it.product(Y,events):
  pieces=[W/'n1_batched'/f'{year}_{ev}_{i:04}_{i+2189:04}.csv'for i in range(0,8760,2190)]
  scan('年度N-1',year,ev,pieces,0,8760)
 for (k,(a,z)),event in it.product(windows.items(),events):
  scan('离网N-1',k,event,[W/f'n1-island_{k}_{event}.csv'],a,z-1)
 assert len(keys)==193786 and len(roll)==67
 tab('05_时序全工况.csv',roll);tab('05_不利区间.csv',areas)
 controls=data(W/'reverse_dispatch/results.csv')
 assert len(index(controls,'series event hour'))==12 and all(yes(x,'target_achieved') and float(x['lost_mw'])>0 for x in controls)
 summ={}
 for cat in ('正常并网','离网与恢复','年度N-1','离网N-1'):
  g=[x for x in roll if x['口径']==cat]
  summ[cat]={m:sum(r[m] or 0 for r in g) for m in ['计划','有效','站级电压越限','支路与电压越研究限值','超过铭牌','负荷失电','P反送','Q反送','Q吸收越限','电源越额定']}
  summ[cat]["含母线支路数据"]=sum(r["有效"]for r in g if r["站级电压越限"]!="")
  for m,func in [('最高支路负载率_pct',max),('P最小_MW',min),('Q最小_Mvar',min),('最大失电_MW',max)]:
   summ[cat][m]=func([r[m] for r in g if r[m]!=''],default=None)
 dump('step5.json',summ);print(summ);source_ledger(files,'05_原始文件.csv')
if __name__=='__main__':run()
