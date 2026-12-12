from audit_core import *
def run():
 out={}; c=data(U/'input/p_curves.csv'); raw=data(U/'source/delivery/p_curves.csv')
 assert len(c)==len(raw)==8760 and all(int(r['hour'])==i==int(raw[i]['hour']) for i,r in enumerate(c))
 groups=[k[:-5] for k in c[0] if k.endswith('__SOC')]
 assert len(groups)==7
 mod=[];totals=[]
 for g in groups:
  prefix=g+'__'; pk=[prefix+'P_'+s for s in ('PV','WT','BESS','DG','GRID','LOAD_IMP','LOAD_NON')]
  residual=[];soc=[]
  for i,r in enumerate(c):
   vals=[float(r[k]) for k in pk];soc.append(float(r[prefix+'SOC']));residual.append(abs(sum(vals)))
   assert all(map(math.isfinite,vals)) and .05<=soc[-1]<=.95 and residual[-1]<.0005,(g,i)
   if g in Y:
    o=raw[i]
    assert r[prefix+'STATE']==o[prefix+'STATE']=='G'
    assert abs(float(o[prefix+'SOC'])-soc[-1])<1e-8
    assert max(abs(float(r[k])-float(o[k]))for k in pk if k not in pk[2:4])<1e-7
    dg=float(o[pk[3]])
    assert vals[3]==0 and abs(vals[2]-float(o[pk[2]])-dg)<2e-6
    if dg>0:
     mod.append(dict(年度=g,起算小时=i,原柴发_MW=dg,原储能_MW=o[pk[2]],交接储能_MW=vals[2],原SOC末=soc[-1],状态='静态重新分配，原SOC未重调度'))
  totals.append(dict(序列=g,小时数=len(c),最大不平衡_MW=max(residual),最小SOC=min(soc),最大SOC=max(soc),并网柴发并入储能小时数=sum(x['年度']==g for x in mod),改配电量_MWh=round(sum(x['原柴发_MW']for x in mod if x['年度']==g),6)))
 tab('01_全年序列.csv',totals);tab('01_柴发转储能.csv',mod);out['profiles']=totals
 sys.path.insert(0,str(W));import step5_native as native
 prof,err=native.profiles();out['Y1_mapping_max_mw']=max(err.values())
 sections=data(U/'out/sections.csv');el=data(U/'out/tr4_element_P.csv');hr=data(HAND/'sections.csv')
 reps=data(U/'input/p_curves_mode_reps.csv')
 assert len(sections)==len(el)==len(hr)==42
 assert C.Counter(r['kind']for r in sections)=={'mode':9,'cluster':26,'extreme':7}
 sec=[]
 for n,(s,e,h) in enumerate(zip(sections,el,hr),1):
  sid=f'S{n:03}';assert sid==s['section_id']==e['section_id']==h['section_id']
  i=int(e['hour_used']);g=s['group'];dur=float(s['dt_h'])
  assert i==int(h['hour'])==int(float(s['t_start_h'])) and g==h['group']==e['group'] and 0<dur<=1 and s['state']==h['state']
  k=[x for x in h if x.endswith('_p_mw')];assert len(k)==18
  diff=max(abs(float(h[x])-float(e[x[:-5]])) for x in k)
  assert diff<.0005 and abs(sum(float(h[x])for x in k))<.0005,(sid,diff)
  assert abs(sum(float(h[x+'_p_mw']) for x in ('MOTOR_I','MOTOR_II','LOAD_I_IMPORTANT','LOAD_II_IMPORTANT'))-float(s['P_LOAD_IMP']))<.0005
  if s['kind']=='mode':
   sources=[q for q in reps if q['group']==g and abs(float(q['t_start_h'])-float(s['t_start_h']))<2e-6 and abs(float(q['dt_h'])-dur)<2e-6]
  else:sources=[{x.split('__')[1]:v for x,v in c[i].items() if x.startswith(g+'__')}]
  fields='P_PV P_BESS P_DG P_GRID P_LOAD_IMP P_LOAD_NON SOC'.split()
  consistent=any(max(abs(float(q[k])-float(s[k]))for k in fields)<.0005 for q in sources)
  assert consistent,(sid,len(sources))
  soc_before=float(c[i-1][g+'__SOC']) if i>0 and float(s['t_start_h'])==i else None
  sec.append(dict(**h,t_start_h=s['t_start_h'],dt_h=dur,SOC_at_segment_end=s['SOC'],upstream_SOC_at_hour_start_if_aligned=soc_before,source_type='分段代表点' if s['kind']=='mode' else '逐时',motor_split_checked=True,max_delta_MW=diff,source_power_fields_consistent=consistent,scope='原始SOC，改配时无逐时能量保证' if any(a['年度']==g and a['起算小时']==i for a in mod) else '分段末值' if dur<1 else '小时末值'))
 tab('02_PF断面与SOC.csv',sec)
 out.update(sections=len(sec),segments_partial=sum(t['dt_h']<1 for t in sec),max_P_error=max(t['max_delta_MW'] for t in sec))
 annual=[a['event_id']for a in rows(HAND/'contingencies.csv')if a['set']=='formal']
 chosen={t['mode_id']for t in rows(HAND/'modes.csv')}
 assert len(annual)==11 and chosen=={f'T4-M{i}' for i in range(19,24)}
 ranks=data(B/'e4/ranking.csv');assert [a['topology']for a in ranks]==['T4','T3','T2','T1']
 results=[];links=[];prelim=None
 for i,base in [(i,B) for i in range(1,5)]+[(4,FU/'e4')]:
  name=f'T{i}';upd=base!=B
  sel=base/'e4'/name;crit=data(sel/'criteria_table.csv');cover=data(sel/'cover.csv')
  choices={a['mode'] for a in cover}; assert len(choices)==5 and (i!=4 or choices==chosen)
  cr=index(crit,'availability event');assert len(cr)==44
  mtx=data(base/'e3'/name/'matrix.csv');mm=index(mtx,'section availability event')
  keys=set(it.product([r['section_id']for r in sec],{a['availability']for a in crit},{a['event']for a in crit}))
  assert set(mm)==keys and len(keys)==1848
  if not upd:
   e2=index(rows(B/'e2'/name/'matrix.csv'),'section availability event');assert set(e2)==keys
  cols=[k for k in mtx[0] if '-M' in k]
  chg=flip=prefer=0
  for ky,r in mm.items():
   mode=cr[ky[1:]]['mode']
   assert mode in choices and r['covered']=='1' and r[mode].startswith('P|'),(name,ky,mode)
   if upd:
    assert set(cols)==set(x for x in prelim[ky] if '-M' in x)
    for col in cols:
     chg+=int(r[col]!=prelim[ky][col]);flip+=int(r[col].startswith('P|')!=prelim[ky][col].startswith('P|'))
    links.append(dict(section=ky[0],availability=ky[1],event=ky[2],chosen_mode=mode,decision=r[mode],source='Q圆更新',operating_basis='静态终态，切换另验'))
   if ky[1] in ('BOTH','MINE_ONLY','NEW_ONLY') and cr[ky[1:]]['pcc']=='ISLAND':prefer+=1
  if i==4 and not upd:prelim=mm
  score=next(z for z in ranks if z['topology']==name)
  results.append(dict(方案=name,版本='无功能力更新' if upd else '基线',场景=len(keys),方式数=len(cols),矩阵格数=len(keys)*len(cols),首选通过=len(keys),有外网转孤岛=prefer,最少方式集合=' '.join(sorted(choices)),开关位差异合计=score['switch_count'],基线供电评分=score['uninterrupted_load'] if not upd else '',更新差异格=chg if upd else '',通过与否变化格=flip if upd else ''))
  if upd:assert flip==0 and prefer==84
 tab('03_接线与覆盖.csv',results);tab('04_方式逐场景.csv',links);out['topologies']=results
 dump('step14.json',out);print(out)
if __name__=='__main__':run()
