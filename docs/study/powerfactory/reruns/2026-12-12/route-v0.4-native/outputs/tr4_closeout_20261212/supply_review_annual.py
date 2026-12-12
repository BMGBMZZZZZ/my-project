"""Two annual T4 demand-window scans. Run after soc_check.py and supply_review.py."""
from supply_review import D,H,df,save,sources,same
import numpy as np
import json

def copper(profiles):
    h=H.parent
    tr=df(h/'build/transformer.csv')
    line=df(h/'build/line.csv')
    mode=df(h/'modes.csv').set_index('mode_id').loc['T4-M21']
    assert mode.pcc=='ISLAND' and mode.SW_TIE_LOAD_10==0
    assert all(mode['SW_TR_MAIN_'+k+'_LV']==1 for k in ('I','II'))
    assert all(mode['SW_LINE_BESS_'+k]==1 for k in 'ABCD')
    def same_value(table,k):
        v,=table[k].unique()
        return float(v)
    main=tr[tr.tr_id.str.startswith('TR_MAIN')]
    bess=tr[tr.tr_id.str.startswith('TR_BESS')]
    feeders=line[line.line_id.str.startswith('LINE_BESS')]
    assert len(main)==2 and len(bess)==len(feeders)==4 and same_value(feeders,'parallel')==1
    assert same_value(main,'vn_hv_kv')==same_value(bess,'vn_hv_kv')==35 and set(main.tap_side)=={'hv'}
    for a in [main,bess]:
        same(a.pcu_kw.to_numpy(),a.ukr_percent.to_numpy()*a.sn_mva.to_numpy()*10,.00001)
    # Copper loss I^2 R, with PF=1 and equal sharing minimizing the sum of squares.
    # P is the real demand downstream of both transformer groups (zero solar and diesel).
    def coefficient(table,n,umax):
        return same_value(table,'pcu_kw')/(1000*n*(same_value(table,'sn_mva')*umax)**2)
    umax=1.10
    # The six monitored buses omit collector ends. Upper bound the BESS HV voltage
    # via 35 kV bus voltage, cable current ceiling and nominal pi model shunt.
    length=same_value(feeders,'length_km')
    z=length*np.hypot(same_value(feeders,'r_ohm_per_km'),same_value(feeders,'x_ohm_per_km'))
    y=length*same_value(feeders,'b1_us_per_km')*1.e-6
    series=same_value(feeders,'rated_current_ka')+y*.5*(35*umax)/np.sqrt(3)
    uc=umax+np.sqrt(3)*z*series/35
    derate=(1+same_value(main,'tap_min')*same_value(main,'tap_step_percent')/100)**2
    assert derate<1 and same_value(main,'tap_neutral')==0
    c0=coefficient(bess,3,umax)
    c1=coefficient(main,2,umax)
    c2=coefficient(bess,3,uc)
    c3=c1*derate
    summary=[]
    details=[]
    for year,x in profiles.groupby('year'):
        p=-(x.load_imp_mw+x.load_non_mw).to_numpy()
        assert len(p)==8760
        same(p[7:9],[23.49,22])
        aa=p[:-1]**2+p[1:]**2
        demand=p[:-1]+p[1:]
        original=np.r_[.5,x.soc_archived.to_numpy()[:-2]]
        for scenario,soc in [('original',original),('unreplenished',np.r_[.5,x.soc_if_unreplenished.to_numpy()[:-2]]),('A',x.A_soc_start.to_numpy()[:-1]),('B',x.B_soc_start.to_numpy()[:-1])]:
            ac_budget=(soc-.10)*240*.95
            narrow=ac_budget-demand
            for label,cb,cm in [('LV_at_1p10',c0,c1),('HV_relaxed',c2,c3)]:
                b=aa*cb
                m=aa*cm
                margin=narrow-b-m
                bad=margin < -1e-8
                summary.append(dict(year=year,scenario=scenario,method=label,windows=len(p)-1,insufficient=int(bad.sum()),new_due_to_copper=int((bad&(narrow>=0)).sum()),
                       worst_hour=int(margin.argmin()),minimum_margin_AC_kWh=1000*margin.min(),H7_SOC=soc[7],H7_net_allowance_kWh=1000*narrow[7],H7_stepup_cu_kWh=1000*b[7],
                       H7_main_cu_kWh=1000*m[7],H7_margin_AC_kWh=1000*margin[7],H7_required_SOC_lower_bound=.10+(demand[7]+b[7]+m[7])/(240*.95)))
                if label=='HV_relaxed':
                    for j in np.where(bad)[0]:
                        details.append(dict(year=year,scenario=scenario,hour=int(j),p1_mw=p[j],p2_mw=p[j+1],soc_start=soc[j],ac_budget_MWh=ac_budget[j],stepup_cu_kWh=1000*b[j],main_cu_kWh=1000*m[j],shortfall_AC_kWh=-1000*margin[j]))
    save('copper',summary)
    save('copper_windows',details)
    return dict(station_pu_max=umax,collector_end_pu_max=uc,cable_series_current_kA_max=series,tap_relaxation_factor=derate,
        stepup_kW=same_value(bess,'pcu_kw'),main_kW=same_value(main,'pcu_kw'),collector_ohm=z,cable_siemens=y,summary=summary)

def annual():
    profiles=df(D/'soc_check_plan.csv')
    hourly=df(D/'supply_review_energy.csv')
    max_dc=hourly.loc[(hourly.online==3)&(hourly['case'].str.startswith('all_')),'dc_mwh'].max()
    # Use measured AC network-loss rate from H7674/H7675 at full load as an illustrative sensitivity only.
    block=profiles[(profiles.year=='Y0001')&profiles.hour.isin([7674,7675])]
    ac_load=-(block.load_imp_mw+block.load_non_mw).sum()
    example_rate=max_dc*.95/ac_load-1
    summary=[]
    events=[]
    for year,x in profiles.groupby('year'):
        assert np.array_equal(x.hour,np.arange(8760))
        starts={'original':np.r_[.50,x.soc_archived.to_numpy()[:-2]],
                'unreplenished':np.r_[.50,x.soc_if_unreplenished.to_numpy()[:-2]],
                'A':x.A_soc_start.to_numpy()[:-1],'B':x.B_soc_start.to_numpy()[:-1]}
        for mode,v in [('full',-x.load_imp_mw-x.load_non_mw),('essential',-x.load_imp_mw)]:
            ac=v.to_numpy()[:-1]+v.to_numpy()[1:]
            for name,soc in starts.items():
                available=(soc-.1)*240
                losses=[0.,.02] if mode=='essential' else [0.,example_rate,.02]
                for rate in losses:
                    need=ac*(1+rate)/.95
                    margin=available-need
                    i=int(margin.argmin())
                    summary.append(dict(year=year,load=mode,scenario=name,overhead_pct=rate*100,
                        windows=len(ac),deficit_count=int((margin<0).sum()),worst_start_hour=i,
                        soc_before=soc[i],energy_load_MWh=ac[i],available_DC_MWh=available[i],need_DC_MWh=need[i],
                        margin_DC_MWh=margin[i],lowest_acceptable_extra_pct=float((available*.95/ac-1).min()*100)))
                    if mode=='full' and rate==0 and name=='unreplenished':
                        events.extend(dict(year=year,hour=int(j),soc_start=soc[j],load_ac_MWh=ac[j],
                              available_dc_MWh=available[j],need_dc_MWh=need[j],shortfall_dc_MWh=-margin[j]) for j in np.where(margin<0)[0])
    save('annual',summary)
    save('annual_shortfalls',events)
    print('Projected overhead %',example_rate*100)
    check=copper(profiles)
    check['source_sha256']=sources
    (D/'supply_review_annual.json').write_text(json.dumps(check,ensure_ascii=False,indent=2),encoding='utf8')
    print('Hashes',json.dumps(sources))
    for item in summary:
        if item['scenario'] in ['unreplenished','B']:
            print(*(item[k] for k in ('year','load','scenario','overhead_pct','deficit_count','worst_start_hour','margin_DC_MWh','lowest_acceptable_extra_pct')))
if __name__=='__main__':
    annual()

