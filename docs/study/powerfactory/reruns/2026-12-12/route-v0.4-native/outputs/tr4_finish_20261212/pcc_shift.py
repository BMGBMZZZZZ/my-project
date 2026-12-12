"""TR4 T4 fixed pre-contingency schedule, screened against every recorded PCC.
Uses archived event losses and active topology, then reruns normal balanced AC.
"""
import sys, csv, math, json, hashlib
from pathlib import Path
import numpy as np
HERE=Path(__file__).resolve().parent
OUT=HERE.parent
ROOT=OUT.parent
OLD=OUT/'tr4_closeout_20261212'
REC=OUT/'tr4_pf_recovery_20261212'
sys.path[:0]=[str(OLD),str(REC/'ac')]
from audit_core import data,rows,sha,num,HAND,W,Y
import normal_ac as ac

def write(name,records):
    with (HERE/name).open('w',encoding='utf-8-sig',newline='') as fp:
        writer=csv.DictWriter(fp,fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)

def matrix(year,baseline):
    topology={r['事件']:r for r in rows(REC/'screen/PCC_两年度22组汇总.csv') if r['年度']==year}
    cases=[r for r in rows(OLD/'05_时序全工况.csv') if r['序列']==year]
    names=[r['事件'] for r in cases]
    assert len(set(names))==len(names)==11 and names[0]=='NONE'
    old_hash={r['path']:r['sha256'] for r in rows(OLD/'05_原始文件.csv')}
    arrays=[]
    for m in cases:
        group=[]
        for src in m['依据'].split(' | '):
            assert sha(ROOT/src)==old_hash[src]
            for r in rows(ROOT/src):
                assert int(r['hour'])==len(group)
                group.append(float(r['pcc_p_mw']))
        assert len(group)==8760
        arrays.append(group)
    raw=np.array(arrays)
    available=np.array([len(topology[e]['在网储能'].split())/4 for e in names])[:,None]
    assert all(available[j,0]==(.5 if e.startswith('BUSFAULT_BUS_NEW_35_') else 1.) for j,e in enumerate(names))
    b=ac.arr(baseline,'B_bess_mw')
    old=ac.arr(baseline,'bess_mw')
    base_pcc=raw-available*(b-old)
    assert sum((base_pcc>22.500001).flat)==sum(int(topology[e]['B超限数'])for e in names)
    return names,available,base_pcc,topology

def shift(b,g,pcc,factor,target):
    # Each row is a mutually exclusive topology. Size the common step by the worst row.
    requested=np.maximum(0.,np.max((pcc-target)/factor,axis=0))
    inc=np.ceil((requested-1.e-10)*1000)/1000
    assert np.all(g>=inc-1.e-9) and np.all(b[inc>0]>=0)
    assert np.max(b+inc)<100.000001
    floor=22.45
    spare=np.maximum(0.,np.minimum.reduce([b, floor-g, np.min((target-pcc)/factor,axis=0)]))
    taken=np.zeros_like(inc)
    links=[]
    for i in np.flatnonzero(inc>0):
        # Avoid a charge/discharge sign change. Only bring forward positive grid purchase.
        choice=next((j for j in range(i-1,-1,-1) if spare[j]-taken[j]>=inc[i]-1.e-10),None)
        if choice is None:raise ValueError(('no donor',i))
        taken[choice]+=inc[i]
        links.append((int(i),int(choice),float(inc[i])))
    return inc-taken,links

def simulate_normal(profile,year,bess):
    origin=next(r for r in rows(OLD/'05_时序全工况.csv') if r['序列']==year and r['事件']=='NONE')
    ref=data(ROOT/origin['依据'])
    cap={k:ac.arr(ref,k+('_on' if year=='Y0010' else '')) for k in ac.s.CAPS}
    power=0.
    for section in ('I','II'):
        demand=-sum(ac.arr(profile,n+'_p_mw')*complex(1,ac.load[n]) for n in
                    ('LOAD_'+section+'_IMPORTANT','LOAD_'+section+'_GENERAL','MOTOR_'+section))
        u,load=ac.load_side(demand,cap['CAP_LOAD_'+section])
        power+=load
    pv=ac.arr(profile,'PV_A_p_mw')*4
    return ac.grid_solve(power,pv,bess,cap['CAP_NEW_I']+cap['CAP_NEW_II'])

def main():
    profiles,_=ac.s.profiles()
    rowlist=data(OLD/'soc_check_plan.csv')
    summary=[]; pairs=[]; meters=[]; changed=[]; snapshots=[]; plans=[]
    for y in Y:
        source=[r for r in rowlist if r['year']==y]
        assert [int(r['hour']) for r in source]==list(range(8760))
        b=ac.arr(source,'B_bess_mw')
        grid=ac.arr(source,'B_grid_mw')
        names,factor,pcc,topology=matrix(y,source)
        for reserve_kw in (0,25,50,100):
            target=22.5-reserve_kw/1000
            delta,links=shift(b,grid,pcc,factor,target)
            batt=b+delta
            buy=grid-delta
            assert min(buy)>-1.e-8 and max(buy)<=22.4500001 and max(abs(batt))<100.00001
            assert abs(buy.sum()-grid.sum())<1.e-6 and min(batt[delta!=0])>-1.e-8
            balance=buy+batt+sum(ac.arr(source,k) for k in ('pv_mw','dg_mw','wt_mw','load_imp_mw','load_non_mw'))
            assert max(abs(balance))<2.e-6
            end=.50-np.cumsum(np.where(batt>0,batt/.938,batt*.938))/400.
            start=np.r_[.5,end[:-1]]
            assert np.min(end)>.30-1.e-6 and np.max(end)<.950001
            assert abs(end[-1]-float(source[-1]['B_soc_end']))<1.e-6
            assert np.min(end-ac.arr(source,'B_soc_end'))>=-1.e-6
            after=pcc-factor*delta
            assert after.max()<=target+1.e-7
            assert not np.any((pcc>=-.001)&(after<-.001))
            acp,q,vm=simulate_normal(profiles[y],y,batt)
            assert np.max(acp.real)<=22.500001 and min(acp.real)>-.001
            assert np.max(abs(q))<20.16+1.e-4
            record=dict(year=y,buffer_kW=reserve_kw,import_target_MW=target,
                        shifted_peak_hours=len(links),donor_hours=len(set(j for i,j,a in links)),
                        shifted_MWh=round(sum(v for i,j,v in links),5),max_bess_increment_MW=max(delta),
                        max_donor_period_h=max(i-j for i,j,a in links),normal_AC_max_MW=max(acp.real),
                        normal_AC_max_Q_Mvar=max(acp.imag),normal_AC_min_Q_Mvar=min(acp.imag),
                        normal_AC_over_count=int(np.sum(acp.real>22.500001)),
                        normal_AC_reactive_excess=int(sum(acp.imag>abs(acp.real)*ac.s.TAN+.01)),
                        N1_B_over_count=int((pcc[1:]>22.500001).sum()),N1_screened_over_count=int((after[1:]>22.500001).sum()),
                        N1_max_MW=after[1:].max(),N1_reverse_count=int((after[1:]<-.001).sum()),
                        N1_min_MW=after[1:].min(),min_SOC=end.min(),max_SOC=end.max(),
                        end_SOC=end[-1],annual_import_change_MWh=round(sum(buy-grid),8),
                        B_H7674_SOC=float(source[7674]['B_soc_start']),trial_H7674_SOC=start[7674])
            summary.append(record)
            print(y,reserve_kw,len(links),record['shifted_MWh'],record['normal_AC_max_MW'],after[1:].max(),record['N1_reverse_count'],flush=True)
            if reserve_kw!=50:continue
            for i,j,v in links:
                e=int(np.argmax((pcc[:,i]-target)/factor[:,0]))
                pairs.append(dict(年度=y,目标小时=i,提前少放电小时=j,调整量_MWh=v,控制事故=names[e],
                                  在网比例=factor[e,0],调整前进口_MW=pcc[e,i],调整后估算进口_MW=after[e,i],
                                  供电时段原SOC=source[i]['B_soc_start'],供电时段新SOC=start[i],估算最大购电_前移时刻_MW=after[:,j].max()))
            for k,e in enumerate(names):
                h=int(after[k].argmax())
                meters.append(dict(年度=y,事故=e,方式=topology[e]['方式'],计量点=topology[e]['实际并网点'],在线比例=factor[k,0],
                    原B超限点=int(sum(pcc[k]>22.500001)),调整后超限点=int(sum(after[k]>22.500001)),
                    调整后反送点=int(sum(after[k]<-.001)),最小进口_MW=min(after[k]),最高进口_MW=max(after[k]),峰值小时=h))
            for h in range(8760):
                item=dict(year=y,hour=h,delta_vs_B_MW=round(delta[h],6),grid_MW=round(buy[h],6),bess_MW=round(batt[h],6),
                    SOC_start=round(start[h],9),SOC_end=round(end[h],9),normal_AC_P_MW=round(acp[h].real,8),
                    normal_AC_Q_Mvar=round(acp[h].imag,8),N1_max_est_MW=round(after[1:,h].max(),8))
                plans.append(item)
                if abs(delta[h])>1.e-7:changed.append(item)
            for a in rows(OLD/'02_PF断面与SOC.csv'):
                if a['group']!=y:continue
                h=int(a['hour'])
                snapshots.append(dict(断面=a['section_id'],年度=y,小时=h,相对B有功变化_MW=round(delta[h],6),
                    原始储能_MW=source[h]['bess_mw'],修正储能_MW=round(batt[h],6),原B期初SOC=source[h]['B_soc_start'],
                    修正期初SOC=round(start[h],9),修正期末SOC=round(end[h],9)))
    write('05_调度余量敏感性.csv',summary)
    write('05_同一调度下逐方式核对.csv',meters)
    write('05_电量前移配对.csv',pairs)
    write('05_试算逐时调度.csv',plans)
    write('05_相对B变化点.csv',changed)
    write('02_并网断面回查.csv',snapshots)
if __name__=='__main__':
    if not __debug__:raise RuntimeError('Enable assertions')
    main()
