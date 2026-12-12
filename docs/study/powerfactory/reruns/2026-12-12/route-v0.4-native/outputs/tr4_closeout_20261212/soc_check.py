"""Reconcile both grid-connected years, their source SOC and the PF records.
Run python -B soc_check.py alongside audit_core.py after steps_1_4.py, step_5.py.
Inputs are frozen. No dependency on a PF installation.
"""
from audit_core import *

def run():
    meta=js(U/'source/delivery/batch_summary.json')['p_curves']
    nameplate=meta['registry']
    E=nameplate['BESS']['E_MWh']
    cap=nameplate['GRID']['import_max_MW']
    assert E==400 and cap==22.5 and js(U/'adapt_config.json')['grid_dg_to_bess']
    raw=data(U/'source/delivery/p_curves.csv')
    adapted=data(U/'input/p_curves.csv')
    assert len(raw)==len(adapted)==8760
    series=data(D/'05_时序全工况.csv')
    pf={}; detail=[]; stats=[]; annual={}; schedule=[]; shifts=[]; impacts=[]
    audit={'capacity_mwh':E, 'grid_limit_mw':cap,'initial_soc_inferred':.5,
           'eta_inferred':.938,'soc_floor':.30, 'pcc_loss_allowance_B_mw':.05}
    for item in series:
        y=item['序列']; event=item['事件']
        if y not in Y:continue
        n=0; e=0; peak=-1; h_peak=None; pcc=[]
        for path in item['依据'].split(' | '):
            for r in rows(ROOT/path):
                i=int(r['hour']);assert i==len(pcc) and r['pcc_p_mw']!=''
                q=float(r['pcc_p_mw']);pcc.append(q)
                if q>peak:peak,h_peak=q,i
                if q>cap+1e-6:
                    n+=1;e+=q-cap
                    detail.append(dict(year=y,event=event,hour=i,mode=item['方式'],dispatch_grid_mw=adapted[i][y+'__P_GRID'],
                        pf_pcc_mw=q,above_limit_mw=q-cap,file=path))
        assert len(pcc)==8760
        stats.append(dict(year=y,event=event,points=len(pcc),above_hours=n,peak_mw=peak,first_peak_hour=h_peak,
            above_mwh_if_continuous=e))
        if event=='NONE':pf[y]=pcc
    assert len(stats)==22 and len(detail)==316
    tab('soc_check_PCC.csv', stats)
    tab('soc_check_PCC_excess.csv',detail)
    def integrate(p):
        return (-p/.938 if p>0 else -p*.938)/E
    for y in Y:
        pre=y+'__'
        get=lambda key,source=raw:[float(r[pre+key])for r in source]
        soc=get('SOC');b=get('P_BESS');grid=get('P_GRID');d=get('P_DG')
        a=get('P_BESS',adapted)
        assert soc==get('SOC',adapted) and grid==get('P_GRID',adapted)
        assert all(num(r,pre+'P_DG')==0 and r[pre+'STATE']=='G' for r in adapted)
        assert max(abs(v+u-w) for v,u,w in zip(b,d,a))<1.1e-6
        before=[.5]+soc[:-1]
        est_dis=sum(max(p,0)for p in b)/sum((s-t)*E for p,s,t in zip(b,before,soc) if p>0)
        est_ch=sum((t-s)*E for p,s,t in zip(b,before,soc) if p<0)/sum(max(0,-p) for p in b)
        assert max(abs(x-.938) for x in (est_dis,est_ch))<3e-8
        calc=list(it.accumulate(map(integrate,b),initial=.5))[1:]
        direct=list(it.accumulate(map(integrate,a),initial=.5))[1:]
        residual=max(abs(x-z) for x,z in zip(calc,soc))
        assert residual<5.2e-7
        base_dg={i for i in range(8760) if d[i]>0}
        assert all(soc[i]==.30 and b[i]>=0 for i in base_dg)
        item=audit[y]=dict(charge_fitted=est_ch, discharge_fitted=est_dis,source_soc_max_error=residual,
             dg_hours=len(base_dg), extra_discharge_mwh=sum(d), extra_dc_mwh=sum(d)/.938,
             direct_min_soc=min(direct),direct_end_soc=direct[-1],direct_low_hours=sum(x<.30-1e-6 for x in direct),
             grid_normal_hours=sum(r['year']==y and r['event']=='NONE' for r in detail),
             grid_n1_hours=sum(r['year']==y and r['event']!='NONE' for r in detail),
             pf_pcc_max=max(pf[y]), loss_max_if_scheduled_above_21_mw=max(pf[y][i]-grid[i]for i in range(8760) if grid[i]>21))
        annual[y]={'original':soc,'unreplenished':direct}
        opts={}
        for tag,limit in [('A',cap),('B',cap-.05)]:
            x=[max(0.,round(v-limit,6))for v in grid]
            blocked={i for i in range(8760) if x[i]>0 or d[i]>0}
            new_b=[round(v+u,6)for v,u in zip(a,x)]
            new_g=[round(v-u,6)for v,u in zip(grid,x)]
            donors=set()
            for i in sorted(blocked):
                amount=round(d[i]+x[i],6)
                # Move the latest eligible existing scheduled discharge. No charging from the grid.
                j=next(j for j in range(i-1,-1,-1) if j not in blocked and new_b[j]>=amount and new_g[j]+amount<=limit)
                new_g[j]=round(new_g[j]+amount,6);new_b[j]=round(new_b[j]-amount,6)
                donors.add(j)
                shifts.append(dict(option=tag,year=y,release_hour=i,save_hour=j,advance_hours=i-j,
                        dg_replaced_mwh=d[i],grid_extra_headroom_mwh=x[i],saved_ac_mwh=amount))
            # Carry over only differences relative to the archived hourly SOC. Also integrate independently.
            delta=0.;new_s=[];closed=[];p_res=[];estimated=[];Changed=[]
            for i in range(8760):
                delta=round(delta+b[i]-new_b[i],6)
                assert delta>=0 and (b[i]>=0 and new_b[i]>=0 or b[i]==new_b[i])
                new_s.append(soc[i]+delta/(E*.938))
                closed.append((closed[-1] if closed else .5)+integrate(new_b[i]))
                assert .30-1e-6<=closed[-1]<=.95+1e-6 and .3<=new_s[-1]<=.95
                assert 0<=new_g[i]<=limit and abs(new_b[i])<=nameplate['BESS']['rated_MW']
                p_res.append(abs(sum(float(raw[i][pre+f])for f in ('P_PV','P_WT','P_LOAD_IMP','P_LOAD_NON'))+new_g[i]+new_b[i]))
                estimated.append(pf[y][i]+new_g[i]-grid[i])
                if abs(new_g[i]-grid[i])>1e-6:Changed.append(i)
            assert abs(sum(new_g)-sum(grid)-sum(d))<1e-6 and delta==0 and max(p_res)<2e-6
            assert max(abs(k-l)for k,l in zip(new_s,closed))<5.2e-7
            assert (tag=='A' or max(estimated)<cap)
            item[tag]=dict(donor_hours=len(donors),max_advance_hours=max(r['advance_hours']for r in shifts if r['option']==tag and r['year']==y),
                changed_dispatch_hours=len(Changed),soc_end_changed_hours=sum(abs(s-z)>1e-6 for s,z in zip(new_s,soc)),
                min_soc=min(new_s),max_soc=max(new_s),max_mw_residual=max(p_res),max_dispatch_mw=max(new_g),
                extra_grid_mwh=sum(new_g)-sum(grid),max_pcc_with_frozen_loss=max(estimated),high_hours_frozen_loss=sum(v>cap+1e-6 for v in estimated))
            annual[y][tag]=new_s;opts[tag]=(new_b,new_g,new_s,estimated)
        for i in range(8760):
            row=dict(year=y,hour=i,pv_mw=raw[i][pre+'P_PV'],wt_mw=raw[i][pre+'P_WT'],load_imp_mw=raw[i][pre+'P_LOAD_IMP'],
                load_non_mw=raw[i][pre+'P_LOAD_NON'],dg_mw=0,grid_mw=grid[i],bess_mw=a[i],soc_archived=soc[i],
                soc_if_unreplenished=round(direct[i],9),pf_pcc_original_mw=round(pf[y][i],8))
            for tag,(new_b,new_g,new_s,estimated) in opts.items():
                for fld,v in zip(['bess_mw','grid_mw','soc_start','soc_end','pcc_frozen_loss_mw'],
                    [new_b[i],new_g[i],new_s[i-1] if i else .5,new_s[i],estimated[i]]):
                    row[tag+'_'+fld]=round(v,9)
            schedule.append(row)
    start=[dict(scenario=k,soc_start=v[7673])for k,v in annual['Y0001'].items()]
    tab('soc_check_starts.csv',start)
    tab('soc_check_plan.csv',schedule)
    tab('soc_check_shift.csv',shifts)
    # Provide the 18-element injection rows in the Step 5 profiles() format.
    motor=data(U/'source/TR4_load_8760_v0_2.csv')
    base=data(HAND/'hourly/element_p_y0001.csv')
    for tag,count in [('A',34),('B',65)]:
        replay=[]
        for row in schedule:
            if abs(row[tag+'_grid_mw']-row['grid_mw'])<1e-6:continue
            y=row['year'];i=row['hour'];grid=row[tag+'_grid_mw'];p=row[tag+'_bess_mw']
            assert int(base[i]['hour'])==i and base[i]['timestamp']==motor[i]['timestamp']
            out=dict(hour=i,timestamp=base[i]['timestamp'],section_id=f'{y}-H{i:04}',series=y,
                state='G',operation_state=base[i]['operation_state'],source_soc=row[tag+'_soc_end'],
                source_pcc_mw=grid,source_dg_online=0,source_bess_online=num(adapted[i],y+'__ON_BESS'))
            m1,m2=[float(motor[i][f'P_motor_{v}_kw'])/1000 for v in (1,2)]
            imp=(float(row['load_imp_mw'])+m1+m2)/2;general=float(row['load_non_mw'])/2
            powers={**{'PV_'+k:float(row['pv_mw'])/4 for k in 'ABCD'},**{'BESS_'+k:p/4 for k in 'ABCD'},
                'GEN_A':0,'GEN_B':0,'GRID_35_MINE':grid,'GRID_35_NEW':0,'MOTOR_I':-m1,'MOTOR_II':-m2,
                'LOAD_I_IMPORTANT':imp,'LOAD_II_IMPORTANT':imp,'LOAD_I_GENERAL':general,'LOAD_II_GENERAL':general}
            assert len(powers)==18 and abs(sum(powers.values()))<2e-6 and out['source_bess_online']==1
            out.update({k+'_p_mw':v for k,v in powers.items()})
            replay.append(out)
        assert len(index(replay,'series hour'))==count
        tab(f'soc_check_{tag}{count}.csv', replay)
    for r in rows(D/'02_PF断面与SOC.csv'):
        y=r['group'];i=int(r['hour'])
        record=dict(section_id=r['section_id'],year=y,hour=i,archived_start=r['upstream_SOC_at_hour_start_if_aligned'],
            archived_end=r['SOC_at_segment_end'],scope='年度' if y in Y else '独立离网窗口，保留原值')
        if y in Y:
            rr=schedule[8760*Y.index(y)+i]
            for tag in ('A','B'):
                record[tag+'_P_changed']=abs(rr['grid_mw']-rr[tag+'_grid_mw'])>1e-6
                record[tag+'_SOC_changed']=max(abs(rr[tag+'_soc_'+w]-float(record['archived_'+w]))for w in ['start','end'])>1e-6
                for fld in ['soc_start','soc_end','bess_mw','grid_mw']:record[tag+'_'+fld]=rr[tag+'_'+fld]
        impacts.append(record)
    assert len(impacts)==42 and len(schedule)==17520
    assert not any(r.get('A_P_changed')for r in impacts)
    assert [r['section_id']for r in impacts if r.get('B_P_changed')]==['S003']
    for tag in ['A','B']:
        assert [r['section_id']for r in impacts if r.get(tag+'_SOC_changed')]==['S003','S016','S028']
    tab('soc_check_sections.csv', impacts)
    audit['start_h7674']=start
    dump('soc_check.json',audit)
if __name__=='__main__':run()

