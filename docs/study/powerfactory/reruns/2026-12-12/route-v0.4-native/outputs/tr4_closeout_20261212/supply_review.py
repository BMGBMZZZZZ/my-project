"""Re-audit T4 supply, transfer and S7 reserve. Offline. Python 3.10 + numpy + pandas."""
import sys, csv, json, math, hashlib, itertools, copy, importlib.util
from pathlib import Path
import numpy as np
import pandas as pd

D=Path(__file__).resolve().parent
O=D.parent
A=O/'tr4_archive/TR4-PF-v0.11-2026-12-11/inputs/S7/cases_db74192/projects/tr4-typical'
B=O/'tr4_full_closure_20261211/supply'
R=O/'tr4_remaining_20261211/t4_transfer'
F=O/'tr4_final_validation_20261211/t4_transfer_energy'
G=F.parent/'s7_energy'
V=O/'tr4_v03_20261211'
H=O.parent/'TR4_T4_my-project/docs/study/results/pf_handover/T4/hourly'
P=O/'tr4_t4_20261210_094015/ci_inputs_20261210/sections/projects/tr4/source/delivery/p_curves.csv'
crit=['LOAD_I_IMPORTANT','MOTOR_I','LOAD_II_IMPORTANT','MOTOR_II']
gen=['LOAD_I_GENERAL','LOAD_II_GENERAL']
bess=['BESS_'+x for x in 'ABCD']
hours=(7674,7675)
sources={}
out={}
if not __debug__: raise RuntimeError("Run without -O")
sys.dont_write_bytecode=True

def src(p):
    sources[p.relative_to(O.parent).as_posix()]=hashlib.sha256(p.read_bytes()).hexdigest()
    return p
def js(p):
    return json.loads(src(p).read_text(encoding='utf-8-sig'))
def df(p):
    return pd.read_csv(src(p),encoding='utf-8-sig')
def save(label,rows):
    pd.DataFrame(rows).to_csv(D/('supply_review_'+label+'.csv'),index=False,encoding='utf-8-sig',float_format='%.10g')
def same(a,b,tol=1.e-8):
    if not np.allclose(a,b,atol=tol,rtol=0):
        raise ValueError((a,b))
def module(path):
    spec=importlib.util.spec_from_file_location(path.stem,src(path))
    x=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(x)
    return x

def t4():
    setup=js(B/'h7674_energy_assumptions.json')
    profile=df(P).set_index('hour')
    assert setup['source_dispatch_sha256']==sources[P.relative_to(O.parent).as_posix()]
    schedule=df(H/'element_p_y0001.csv').set_index('hour')
    assert list(profile.index)==list(schedule.index)==list(range(8760))
    h0=hours[0]
    # The previous hour's end SOC is the start of this event.
    start=profile.loc[h0-1,'Y0001__SOC']
    dg=profile.loc[h0,'Y0001__P_DG']
    handover=schedule.loc[h0,[k+'_p_mw' for k in bess]].sum()
    same([start,dg,handover,profile.loc[h0,'Y0001__P_BESS']],[.30,.99,.99,0])
    same(schedule.loc[h0,['GEN_A_p_mw','GEN_B_p_mw']].to_numpy(float),[0,0])
    cap=setup['capacities_mwh_bol']/4*setup['soh_assumption']
    eff,floor=setup['efficiency_assumption'],setup['conservative_floor']
    same([cap,eff,floor],[80,.95,.1])
    out['T4_source']=dict(start_SOC=start,dispatch_hour_DG_MW=dg,original_P_BESS_MW=0,PF_handover_P_BESS_MW=handover,unit_MWh_EOL=cap,efficiency=eff,floor=floor)
    original=js(B/'h7674_pf_static.json')
    hourly,energy={},[]
    base_report=df(B/'h7674_2h_limits.csv').set_index('case',verify_integrity=True)
    units_report=df(B/'h7674_2h_units.csv').set_index(['case','source'],verify_integrity=True)
    assert len(original)==20 and len(base_report)==10 and len(units_report)==32
    for r in original:
        key,hour=r['case'],r['hour']
        use_all=key.startswith('all_')
        active={n:v for n,v in r['sources'].items() if v is not None}
        assert set(active)==set(bess)-{'BESS_'+key.split('_')[-1]}
        assert r['gate'] and r['solved'] and r['pcc_closed']==[0,0]
        assert all(not p['errors'] and not p['warnings'] and p['rc']==0 for p in r['log'])
        assert min(r['voltages'].values())>=.90 and max(r['voltages'].values())<=1.1 and r['max_branch_loading']<=100
        assert max(math.hypot(*pq) for pq in active.values())<=25.2
        for device in crit+gen:
            u=r['loads'][device]
            enabled=use_all or device in crit
            assert u['switch_closed']==enabled and u['energized']==enabled
            want=-schedule.loc[hour,device+'_p_mw'] if enabled else 0.
            same(u['p_mw'] or 0,want,.01)
            same(r['requested_mw'][device],want,1e-6)
        assert (key,hour) not in hourly
        hourly[key,hour]={k:v[0] for k,v in active.items()}
    def calc(key,powers,transfer=False):
        dc={k:sum(p[k] for p in powers)/eff for k in powers[0]}
        soc={k:start-v/cap for k,v in dc.items()}
        end=min(soc.values())
        row=dict(case=key,transfer=transfer,online=len(dc),dc_mwh=sum(dc.values()),minimum_soc=end,required_start=floor+max(dc.values())/cap,
                 surplus_dc_mwh=sum((s-floor)*cap for s in soc.values()),equal_additional_mw=(end-floor)*cap*len(dc)*eff/2)
        assert end>=floor
        if not transfer:
            ref=base_report.loc[key]
            same([row['dc_mwh'],end,row['required_start']],[ref.measured_dc_need_mwh,ref.measured_worst_soc_at_120_min,ref.measured_req_soc_at_floor_10])
            for unit,e in dc.items():
                ref=units_report.loc[(key,unit)]
                same([e,soc[unit]],[ref.dc_energy_need_mwh,ref.soc_end])
        energy.append(row)
        return row
    for key in base_report.index:
        calc(key,[hourly[key,h] for h in hours])
    dynamic=[]
    for name,key in [('four','all_none'),('three','all_A'),('three_critical','critical_A')]:
        file='h7674_dynamic_B1_'+name
        wave=df(B/(file+'.csv'))
        log=js(B/(file+'.json'))
        active=log['expected_units_in_service']
        assert set(active)==set(hourly[key,h0]) and not log['quality_warning_messages'] and log['first_seconds_screen']
        assert wave.time_s.is_monotonic_increasing and wave.time_s.iloc[-1]==8 and not wave.isna().any().any()
        after=wave[wave.time_s>=.5]
        actual=wave[wave.time_s>.5]
        assert actual.pcc_p_mw.abs().max()<.001
        assert actual[[u+'_trip' for u in active]].abs().max().max()==0
        if name!='four': assert actual.BESS_A_p_mw.abs().max()<.001
        assert after[[u+'_P_mw' for u in crit]].min().min()>0
        cut=None
        if 'critical' in name:
            load=after[[n+'_P_mw' for n in gen]].abs().sum(axis=1)
            cut=after.loc[load<=.001,'time_s'].min()
            assert .55<=cut<.555 and load[after.time_s>=cut].max()<=.001
        fmin=after[[u+'_frequency_hz' for u in active]].min().min()
        voltage=after.filter(regex='^BUS_.*_u_pu$')
        assert len(voltage.columns)==6
        same([fmin,voltage.min().min()],[log['frequency_min_hz'],log['min_site_voltage_pu']])
        p=after[[u+'_p_mw' for u in active]].to_numpy()
        t=after.time_s.to_numpy()
        # Replace only 7.5 s of the first hour, preserving a 7200 s total.
        ac_early=(.5*(p[:-1]+p[1:])*np.diff(t)[:,None]).sum(axis=0)/3600
        e0=np.array([hourly[key,7674][u] for u in active])
        e1=np.array([hourly[key,7675][u] for u in active])
        soc=start-(ac_early+(1-(t[-1]-t[0])/3600)*e0+e1)/(eff*cap)
        dynamic.append(dict(case=key,wave_rows=len(wave),fmin_Hz=fmin,umin_pu=voltage.min().min(),first_general_below_1kW_s=cut,
            min_individual_critical_mw=after[[u+'_P_mw' for u in crit]].min().min(),actual_7p5s_MWh=ac_early.sum(),
            final_RMS_MW=p[-1].sum(),first_hour_static_MW=e0.sum(),hybrid_2h_min_soc=soc.min()))
    save('dynamic',dynamic)
    out['T4_dynamic']=dynamic
    transfer(energy,calc)
    save('energy',energy)
    sensitivity(energy,start,cap,eff,floor,hourly)
    out['T4_energy']={}
    for group,prefix in [('full','all_'),('essential','critical_'),('transfer','tie_')]:
        for n in (3,4):
            records=[r for r in energy if r['case'].startswith(prefix) and r['online']==n]
            out['T4_energy'][group+'_'+str(n)]=dict(count=len(records),min_soc=min(r['minimum_soc'] for r in records),
                max_DC_MWh=max(r['dc_mwh'] for r in records),min_surplus_DC_MWh=min(r['surplus_dc_mwh'] for r in records),equal_AC_MW=min(r['equal_additional_mw'] for r in records))

def transfer(energy,calc):
    base=js(R/'transfer_readback.json')
    second=js(F/'pf_hourly_readback.json')
    summary=df(R/'transfer_results.csv').set_index(['year','hour','fault','length_km'],verify_integrity=True)
    energy_table=df(F/'two_hour_energy.csv').set_index(['fault_side','length_km','unavailable'],verify_integrity=True)
    assert len(base['baseline'])==len(energy_table)==20 and len(base['cases'])==len(summary)==len(second)==40
    dead={(x['year'],x['hour'],x['fault']):x for x in base['baseline']}
    assert len(dead)==20
    for (_,h,f),r in dead.items():
        assert set(r['critical_unserved'])=={'LOAD_'+f+'_IMPORTANT','MOTOR_'+f}
    assert {(y,h,f) for y,h,f in dead}=={(y,h,f) for y in ['Y0001','Y0010'] for h in [7,4302,4303,4304] for f in ['I','II']}|{('Y0001',h,f) for h in hours for f in ['I','II']}
    def measure(r,f):
        assert all(r['checks'].values()) and r['normal_incomers_a'][f]==0 and set(r['critical'])==set(crit)
        assert all(z['energized'] and abs(z['p_mw']-z['demand_mw'])<.01 for z in r['critical'].values())
        volt=list(r['voltages'].values())
        tie=max(r['cable']['i1_a'],r['cable']['i2_a'])
        inc=max(r['normal_incomers_a'].values())
        assert min(volt)>=.9 and max(volt)<=1.1 and tie<=700 and 0<inc<=1250
        return [min(volt),max(volt),tie,inc]
    unique={}
    def register(y,h,f,k,off,m):
        key=(y,h,f,k,off)
        if key in unique:
            same(m,unique[key],.001)
        unique[key]=m
    for x in base['cases']:
        y,h,f,k=x['year'],x['hour'],x['fault'],x['length_km']
        m=measure(x,f)
        r=summary.loc[(y,h,f,k)]
        same(m,[r.min_board_pu,r.max_board_pu,r.tie_current_a,r.healthy_normal_incomer_a])
        assert r.all_gates and x['readback']['BUS_LOAD_10_'+f+'_pu'] is None
        recovered=sum(x['critical'][u]['demand_mw'] for u in dead[y,h,f]['critical_unserved'])
        same(recovered+r.remaining_unserved_mw,dead[y,h,f]['lost_total'],1e-5)
        if h==4303: same([recovered,r.remaining_unserved_mw],[5.445,6.30])
        register(y,h,f,k,'none',m)
    assert len(unique)==40
    groups={}
    for x in second:
        h,f,k,off=x['hour'],x['fault_side'],x['length_km'],x['unavailable']
        m=measure(x,f)
        register('Y0001',h,f,k,off,m)
        assert set(x['pcs_p_mw'])==set(bess)-{off}
        assert x['max_branch_loading_pct']<=100
        same(x['max_pcs_s_mva'],max(math.hypot(p,x['pcs_q_mvar'][u]) for u,p in x['pcs_p_mw'].items()))
        assert x['max_pcs_s_mva']<=25.2
        assert x['status']=='通过'
        group=groups.setdefault((f,k,off),{})
        assert h not in group
        group[h]=x['pcs_p_mw']
    assert len(unique)==72 and len(groups)==20
    for (f,k,off),p in groups.items():
        data=calc(f'tie_{f}_{k:g}km_{off}',[p[h] for h in hours],True)
        r=energy_table.loc[(f,k,off)]
        same([data['dc_mwh'],data['minimum_soc'],data['equal_additional_mw']],[r.required_dc_mwh,r.minimum_end_soc,r.even_sharing_aux_power_ac_ceiling_mw])
    points=[dict(year=y,hour=h,fault=f,length_km=k,unavailable=off,min_board_pu=m[0],max_board_pu=m[1],tie_A=m[2],incomer_A=m[3],incomer_above_700A=m[3]>700,sets=('first' if h not in hours else 'second' if off!='none' else 'both')) for (y,h,f,k,off),m in unique.items()]
    save('transfer',points)
    reimport=js(R/'candidate_reimport.json')
    src(R/'T4_Critical_Transfer_Study.pfd')
    assert reimport['file_sha256']==sources[(R/'T4_Critical_Transfer_Study.pfd').relative_to(O.parent).as_posix()]
    want=unique['Y0001',7675,'II',2.,'none']
    same([reimport['voltage_pu'],reimport['cable_current_a']],[want[0],want[2]],.001)
    out['transfer']=dict(dead_cases=len(dead),set1=40,set2=40,overlap=8,unique=len(unique),incomer_over_700A=sum(p['incomer_above_700A'] for p in points),
                         max_incomer_A=max(m[3] for m in unique.values()),max_tie_A=max(m[2] for m in unique.values()),min_board_pu=min(m[0] for m in unique.values()))
    logs={}
    for file in [R/'native_issues.jsonl',F/'native_issues.jsonl',R/'restart_native_issues.jsonl']:
        entries=[json.loads(s) for s in src(file).read_text(encoding='utf-8-sig').splitlines() if s]
        logs[file.parent.name+'/'+file.name]=dict(entries=len(entries),errors=sum(len(e['errors']) for e in entries),warnings=sum(len(e['warnings']) for e in entries),invalid=sum(not e['valid'] or e['rc']!=0 for e in entries))
    out['transfer_logs']=logs
    trials=js(R/'restart_screen.json')
    assert len(trials)==24
    checks=[]
    for t in trials:
        assert t['fault_isolated'] and t['converged']
        dip=max(100*(1-u/t['initial_pu'][s]) for s,u in t['volts_pu'].items())
        same(dip,t['dip_pct'])
        fail=[]
        for field,limit in [('dip_pct',15),('tie_A',700),('normal_incomer_A',1250),('healthy_trafo_loading_pct',100)]:
            if t[field]>limit: fail.append(field)
        checks.append({k:t[k] for k in ['mode','year','hour','fault','motors_starting','assumed_rotor_current_in','dip_pct','tie_A','normal_incomer_A','healthy_trafo_loading_pct']}|dict(screen_ok=not fail,exceeded='/'.join(fail)))
    save('restart',checks)
    out['restart']=pd.DataFrame(checks).groupby(['motors_starting','assumed_rotor_current_in']).agg(
        points=('screen_ok','size'),screened=('screen_ok','sum'),max_dip_pct=('dip_pct','max'),over_15pct=('dip_pct',lambda x:(x>15).sum()),max_tie_A=('tie_A','max'),max_inc_A=('normal_incomer_A','max'),max_tr_pct=('healthy_trafo_loading_pct','max')).reset_index().to_dict('records')

def sensitivity(energy,start,cap,eff,floor,hourly):
    starts=df(D/'soc_check_starts.csv').set_index('scenario',verify_integrity=True)
    assert set(starts.index)=={'original','unreplenished','A','B'}
    same(starts.loc['original','soc_start'],start)
    records=[]
    for scenario,soc in starts.soc_start.items():
        for r in energy:
            group='transfer' if r['transfer'] else 'full' if r['case'].startswith('all_') else 'essential'
            n=r['online']
            change=soc-start
            end=r['minimum_soc']+change
            margin=(soc-floor)*cap*n-r['dc_mwh']
            same(margin,r['surplus_dc_mwh']+n*cap*change)
            first_floor_minutes=None
            if end<floor:
                assert group=='full'
                a,b=[hourly[r['case'],h] for h in hours]
                remaining=(soc-floor)*cap*eff
                assert min(a.values())>0 and remaining>max(a.values())
                first_floor_minutes=min(60*(1+(remaining-a[u])/b[u]) for u in a)
                assert 60<first_floor_minutes<120
            records.append(dict(first_floor_minutes=first_floor_minutes,scenario=scenario,soc_start=soc,group=group,online=n,case=r['case'],dc_need_mwh=r['dc_mwh'],
               required_start=r['required_start'],minimum_soc=end,margin_soc_pp=(end-floor)*100,total_DC_margin_mwh=margin,
               equal_extra_AC_mw=(end-floor)*cap*n*eff/2,pass_energy=end>=floor))
    save('soc_cases',records)
    view=pd.DataFrame(records).groupby(['scenario','group','online'],sort=False).agg(
        start=('soc_start','first'),cases=('case','size'),passed=('pass_energy','sum'),worst_SOC=('minimum_soc','min'),min_margin_pp=('margin_soc_pp','min'),
        min_total_DC_margin_MWh=('total_DC_margin_mwh','min'),limiting_extra_AC_MW=('equal_extra_AC_mw','min')).reset_index()
    save('soc',view)
    out['T4_starts']=view.to_dict('records')
    print(view[view.online==3].to_string(index=False))

def energy_s7():
    helper=module(V/'inputs/reserve_2h_check.py')
    engine=module(A/'mgflow/energy.py')
    for rel in ['schemes/base.json','schemes/S7.json','schemes/S2.json','profiles/tr4_shapes_8760.csv']:
        src(A/rel)
    cfg=helper.load_scheme(A,'S7')
    shapes=helper.load_shapes(A)
    shape=shapes.load_pu.to_numpy()
    assert len(shape)==8760 and np.array_equal(shapes.hour.to_numpy(),np.arange(8760)) and cfg['grid_connected']
    assert cfg['ess_mwh']==80 and cfg['n_ess']==2 and cfg['pcs']['soc_min']==.1 and cfg['pcs']['eff_discharge']==.95
    e4=df(V/'e4_s7_reaccel/direct_start.csv')
    peak,=e4.loc[e4.lf_fraction==.60,'powered_load_mw'].unique()
    same(peak,4.9331481)
    same(cfg['load']['share_F'],.5556)
    legacy=df(G/'hourly_requirements.csv')
    comp=df(G/'reserve_comparison.csv')
    assert len(legacy)==8759*4 and len(comp)==6
    original=cfg['load_mw_per_section']*2
    cap,eff,floor=32.,.95,.10
    for r in comp.itertuples():
        p=(original*.60 if r.mode=='original_peak' else peak)
        factor=r.losses_proportional
        if 'maintained' in r.mode:
            e=np.array([p*2*(1+factor)/eff])
        else:
            a=legacy.loc[(legacy.load_basis==r.mode)&(legacy.added_loss_fraction==factor)].sort_values('window_start_hour')
            same(a.window_start_hour.to_numpy(),np.arange(8759))
            e=(shape[:-1]+shape[1:])*p*(1+factor)/eff
            same(a.p1_mw,p*shape[:-1])
            same(a.p2_mw,p*shape[1:])
            same(a.required_dc_mwh,e)
            same(a.required_soc,floor+e/cap)
        req=floor+e/cap
        same([r.max_two_hour_dc_mwh,r.min_required_soc,r.reserve_rounded_up_percent,r.windows_requiring_more_than_38_percent],
             [e.max(),req.max(),math.ceil(req.max()*100),sum(req>.38)])
    out['S7_legacy']=comp[['mode','losses_proportional','max_two_hour_dc_mwh','min_required_soc','reserve_rounded_up_percent','windows_requiring_more_than_38_percent']].to_dict('records')
    records=[]
    details={'hour':np.arange(8760),'timestamp':shapes.timestamp,'wrap_to_h0':np.arange(8760)==8759}
    # "E4_scaled" scales the pre-event station load by the same factor as the critical load.
    # E4_event_only keeps the historic pre-event schedule for comparison.
    for basis,total,ratio in [('source',original,.5556),('archive60',original,.60),('E4_event_only',original,.60),('E4_scaled',peak/.60,.60)]:
        for scenario,sc in engine.SCENARIOS.items():
            c=copy.deepcopy(cfg)
            c['load_mw_per_section']=total/2
            c['load']['share_F']=ratio
            target=(peak if basis.startswith('E4') else total*ratio)*sc['load_factor']
            values=target*shape
            assert values.max()*1.02<10
            threshold=(values+np.roll(values,-1))/eff
            prefix=basis+'_'+scenario
            if basis=='E4_scaled':
                details[prefix+'_required']=floor+threshold/cap
                details[prefix+'_required_plus2pct']=floor+threshold*1.02/cap
            for level in sorted(set([30,36,38,42,43,44,math.ceil((floor+max(threshold)*1.02/cap)*100),math.ceil((floor+max(threshold)/cap)*100)])):
                c['pcs']['soc_island_reserve']=level/100
                bol=engine.summary(engine.run(c,'grid',scenario,shapes),'grid')
                end=copy.deepcopy(c)
                end['ess_mwh']=64
                trajectory=engine.run(end,'grid',scenario,shapes)
                start=np.r_[end['pcs']['soc_init'],trajectory.soc.to_numpy()[:-1]]
                if basis.startswith('E4'):
                    details[prefix+'_start_'+str(level)]=start
                for addon in (0,.02):
                    required=floor+threshold*(1+addon)/cap
                    fixed=required>level/100+1e-9
                    fail=required>start+1e-9
                    deficit=np.maximum(required-start,0)*cap
                    records.append(dict(basis=basis,scenario=scenario,total_peak_MW=total*sc['load_factor'],critical_peak_MW=target,extra=addon,
                      reserve_pct=level,min_requirement_pct=required.max()*100,rounded_pct=math.ceil(required.max()*100),worst_requirement_hour=int(required.argmax()),
                      fixed_insufficient_8759=int(fixed[:-1].sum()),actual_insufficient_8759=int(fail[:-1].sum()),fixed_insufficient_8760=int(fixed.sum()),
                      actual_insufficient_8760=int(fail.sum()),max_shortfall_DC_MWh=deficit.max(),max_shortfall_hour=int(deficit.argmax()) if fail.any() else None,
                      min_SOC_EoL=start.min(),pv_used_BoL_pct=bol['pv_used_pct'],imports_BoL_MWh=bol['import_mwh'],shed_BoL_MWh=bol['shed_mwh']))
    save('S7_dispatch',records)
    save('S7_windows',details)
    q=pd.DataFrame(records)
    out['S7_reference']=[]
    for variant,basis in [('energy_origin','source'),('energy_60','archive60')]:
        summary=js(D/variant/'S7_summary.json')
        assert all(summary['self_check_01_energy'].values())
        for scenario in engine.SCENARIOS:
            record=summary['impact']['grid/'+scenario]
            rows=q[(q.basis==basis)&(q.scenario==scenario)&(q.extra==0)].set_index('reserve_pct')
            r=rows.loc[round(record['reserve_new']*100)]
            same([r.pv_used_BoL_pct,r.imports_BoL_MWh],[record['pv_used_pct'][1],record['import_mwh'][1]])
            same([rows.loc[30].pv_used_BoL_pct,rows.loc[30].imports_BoL_MWh],[record['pv_used_pct'][0],record['import_mwh'][0]])
            out['S7_reference'].append(dict(basis=basis,scenario=scenario,prior_5decimals=record['hours_fail_with_new_reserve_eol'],unrounded=int(r.actual_insufficient_8760)))
    out['S7_scaled']=q[(q.basis=='E4_scaled')&q.reserve_pct.isin([38,42,43,47])][['scenario','extra','reserve_pct','rounded_pct','fixed_insufficient_8759','actual_insufficient_8759','actual_insufficient_8760','pv_used_BoL_pct','imports_BoL_MWh']].to_dict('records')
    out['S2']={}
    c=helper.load_scheme(A,'S2')
    assert not c['grid_connected']
    for variant,share in [('energy_origin',.5556),('energy_60',.60)]:
        ref=js(D/variant/'S2_summary.json')
        assert ref['regimes']==['island'] and all(ref['self_check_01_energy'].values())
        c['load']['share_F']=share
        for case,sc in engine.SCENARIOS.items():
            raw=engine.run(c,'island',case,shapes)
            rem=raw.shed_mw-raw.load_req_mw*(1-share)
            loss=rem.clip(lower=0)
            refcase=ref['impact']['island/'+case]
            same([round(loss.sum(),1),int((loss>1e-6).sum())],[refcase['shed_f_mwh'][0],refcase['shed_f_hours'][0]])
            out['S2'][variant+'_'+case]=dict(regime='island',reserve_2h='not applicable',critical_share=share,critical_shed_MWh=loss.sum(),critical_shed_hours=int((loss>1e-6).sum()))

if __name__=='__main__':
    t4()
    energy_s7()
    out['source_sha256']=sources
    (D/'supply_review.json').write_text(json.dumps(out,ensure_ascii=False,indent=2,allow_nan=False,default=lambda v:v.item()),encoding='utf-8')
    print('Verified T4 3 waveforms, 20 static, 40+40 transfer, 24 restart, S7 35036 reference rows and S2 island.')
    print(out['S7_reference'],out['S7_scaled'],out['S2'])

