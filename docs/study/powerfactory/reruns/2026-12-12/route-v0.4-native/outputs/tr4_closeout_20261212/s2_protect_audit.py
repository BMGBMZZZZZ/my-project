"""Scheme 2 archival cross-check. Run python -I -B s2_protect_audit.py. No PF calls."""
from pathlib import Path
import csv, hashlib, json, sys
from collections import Counter
import pandas as pd
import numpy as np
if not __debug__:
    raise RuntimeError("Assertions required")
here=Path(__file__).resolve().parent
root=here.parent
a=root/'tr4_full_closure_20261211/step78'
b=root/'tr4_remaining_20261211/s2_fallback'
c=root/'tr4_final_validation_20261211/s2_native'
d=root/'tr4_v03_20261211/e3_time_chain'
sources={}
summary={}
def track(path):
    sources[path.relative_to(root).as_posix()]=hashlib.sha256(path.read_bytes()).hexdigest()
    return path
def sha(path):
    track(path)
    return sources[path.relative_to(root).as_posix()]
def read(path):
    return json.loads(track(path).read_text('utf-8-sig'))
def frame(path):
    return pd.read_csv(track(path),float_precision='round_trip')
def write(name,rows):
    pd.DataFrame(rows).to_csv(here/('s2_protect_'+name+'.csv'),encoding='utf-8-sig',index=False)
def close(x,y):
    return (x is y is None) or (x is not None and y is not None and abs(x-y)<1e-7)
def split(x):return set(x.split('|')) if x else set()
def check_counts(df,n,keys):
    assert len(df)==n and not df.duplicated(keys).any()
key=['state','section','limit_pu','bus','fault','sample']
r=frame(d/'primary_refusal.csv')
s=frame(d/'fault_clearance_times.csv')
t=frame(d/'pcs_2s_margins.csv')
g=frame(d/'bc35_failure.csv')
check_counts(r,4928,key)
check_counts(t,15972,['detail_line','breaker_failure'])
assert len(s)==9218 and s.stage_s.notna().sum()==7986 and s.loc[s.stage_s.isna(),'relay'].eq('ZERO').all()
assert len(frame(d/'legacy_gaps.csv'))==376
assert t.detail_line.value_counts().eq(2).all()
assert len(g)==264 and g.breaker_failure.all() and g.relay.eq('BC35').all()
assert np.allclose(g.budget_s,1.31)
assert set(g.detail_line)==set(t.loc[(t.relay=='BC35') & (t.role==g.role.iloc[0]) & t.breaker_failure,'detail_line'])
def paired(left,right,field,keys):
    x=right.iloc[left[field].astype(int).to_numpy()-2].reset_index(drop=True)
    y=left.reset_index(drop=True)
    for k in keys:
        assert (x[k].eq(y[k]) | (x[k].isna() & y[k].isna())).all(), (field,k)
    return x
paired(t,s,'detail_line',key+['fault_line','role','relay','stage_s','static_ok'])
assert np.allclose(t.stage_s+.06+.25*t.breaker_failure,t.budget_s)
assert np.allclose(t.budget_s+t.margin_to_2s,2)
assert not any(x.clearance_proven.any() for x in (s,t,r,g))
u=s[s.static_ok.notna()]
assert (u.static_ok == (u.e2_path_ok.eq(True)&u.static_pickup.eq(True)&u.sensitivity_ok.eq(True))).all()
backup=r[r.backup_row.notna()]
stage=paired(backup,s,'backup_row',key+['fault_line'])
assert backup.backup.tolist()==stage.relay.tolist()
assert (backup.static_result.eq('静态条件满足').to_numpy()==stage.static_ok.to_numpy()).all()
summary['E3']={'faults':len(r),'stages':len(s),'no_zero_sequence_time':int(s.stage_s.isna().sum()),
               'budgets':len(t),'legacy_gaps':376,'bc35_failure':len(g),'actual_proof':0,'limits':{}}
for limit,rows in r.groupby('limit_pu'):
    valid=rows.static_result.eq('静态条件满足')
    summary['E3']['limits'][str(limit)]={'faults':len(rows),'first_backup':int(rows.backup.notna().sum()),
      'static_ok':int(valid.sum()),'static_no_remaining_source':int((valid&rows.remaining_source.isna()).sum())}
old=read(a/'s2_native_faults.json')
check_counts(pd.DataFrame(old),256,['state','limit','location','fault'])
assert all(v['rc']==0 and v['valid'] and not v['errors'] for v in old if v['status']=='solved')
old_counts=Counter('dead' if v['status']=='deenergized_before_fault' else 'warning' if v['warnings'] else 'clean' for v in old)
traces=read(a/'s2_native_trace.json')
check_counts(pd.DataFrame(traces),92,['state','limit','location','fault','variation'])
for v in traces:
    tr=v['trace']
    assert tr['code']==tr['initial_event']==0 and v['fault']=='3PH'
    assert all(k['rc']==0 for k in tr['steps'])
    bus=v['location']
    if bus.startswith('S'):
        assert v['source_paths_after'] and not v['confirmed_open']
    else:
        assert not v['source_paths_after']
        expected=(.27,'FX'+bus[-1]) if bus.startswith('X') and v['variation']=='normal' else (
          (.68,'T'+bus[-1]+'H') if bus.startswith('L') else (.47,'LF'+bus[-1]))
        [(time,breaker)]=v['confirmed_open']
        assert breaker==expected[1] and close(time,expected[0])
        assert any(close(time,q['switches'].get('CB_'+breaker)) for item in tr['steps'] for q in item['relay'].values())
imported=read(a/'s2_reimport.json')
assert imported['pfd_sha256']==sha(a/'S2_native_relays.pfd')
for tag,target in [('X1',.27),('F1',.47),('L1',.68),('S1',None)]:
    assert close(imported['verified'][tag]['switch_time_s'],target)
legacy=frame(a/'s2_isolation_paths.csv')
lk=['state','pcs_limit','bus','fault','scenario']
check_counts(legacy,224,lk)
details=read(a/'s2_isolation_log.json')
indexed=legacy.set_index(lk)
assert len(details)==legacy.cleared_pf_island.notna().sum()==142
for v in details:
    row=indexed.loc[tuple(v[k] for k in lk)]
    end=v['alternative'] or v['first']
    assert int(row.cleared_pf_island)==int(not end['sources'] and not end['energized'])
    assert row.native_pilot_warning_count==len(v['short_fault']['warnings'])
diagnostics=read(b/'pf_grounding_variants.json')['tests']
assert len(read(b/'probe_s2.json')['tests'])==96 and len(diagnostics)==168
for v in diagnostics:
    quality=v['valid'] and v['rc']==0 and not v['warnings'] and not v['errors'] and all(n is not None and 0<=n<1.5 for n in v['phase_u_pu'])
    assert bool(quality)==v['plausible_phase_voltages']==(v['fault'] in ('3PH','LLG'))
summary['static']={'points':old_counts,'traces':len(traces),'trace_still_fed':sum(bool(v['source_paths_after'])for v in traces),
  'old_paths':len(legacy),'isolated':int(legacy.cleared_pf_island.eq(1).sum()),
  'isolated_with_warning':int((legacy.cleared_pf_island.eq(1)&legacy.native_pilot_warning_count.gt(0)).sum()),
  'still_fed':int(legacy.cleared_pf_island.eq(0).sum()),'no_pickup':int(legacy.cleared_pf_island.isna().sum()),
  'variants':168,'excluded_LL_LG':84}
# Zone flags are distinct from fault cases. Joined buses require local pickup,
# adjacent restraint and check-zone pickup. Split buses only need local pickup.
fk=['state','section','limit','sample','point','fault','resistance_ohm']
def permit(group,col):
    p=group.pivot(index=fk,columns='zone',values=col).reset_index()
    joined=p.state.str.startswith('I01_')
    assert joined.equals(p.check.notna())
    assert (p.loc[joined,['S1','S2']].notna()).all().all()
    p['permit']='-'
    for side,other in [('S1','S2'),('S2','S1')]:
        chosen=p[side].eq(1)&(~joined|(p[other].eq(0)&p.check.eq(1)))
        assert p.loc[chosen,'permit'].eq('-').all()
        p.loc[chosen,'permit']=side
    p['expected']=p.point.where(p.point.isin(['S1','S2']),'-')
    return p
exceptions=[]
margin={}
summary['CT']={}
for suffix,ratio in [('',1.),('_half',.5)]:
    m=frame(b/f'phase_zone_matrix{suffix}.csv')
    check_counts(m,6750,fk+['zone'])
    assert m.status.eq('secure').all() and m.control_residual_pu.max()<1e-7 and m.bus_kcl_error_A.max()<.002
    fault=m.expected.eq('trip')
    assert (m.assured_trip.eq(1)==fault).all() and (m.assured_hold.eq(1)==~fault).all()
    assert (m.trip_margin_A.ge(0)==fault).all() and (m.hold_margin_A.gt(0)==~fault).all()
    checks=read(b/f'phase_zone_check{suffix}.json')
    assert checks['source_solver_sha256']==sha(a.parent/'step6/named_scheme_abc.py')
    for z in checks['branches']:
        x=np.array(list(z['branch_A'].values()))
        iy=x[:,:,0]+1j*x[:,:,1]
        delta=abs(iy.sum(0));rest=.5*abs(iy).sum(0)
        ref=z['decision']
        assert np.allclose(delta,ref['diff']) and np.allclose(rest,ref['rest'])
        assert close(max(delta-.10*rest-np.maximum(100,.21*rest)),ref['trip_margin_A'])
        assert close(min(np.maximum(100,.19*rest)-delta-.10*rest),ref['hold_margin_A'])
    normal=permit(m,'assured_trip')
    assert normal.expected.eq(normal.permit).all()
    blind=permit(m,'trip_without_ground')
    wrong=blind[blind.expected!=blind.permit].copy()
    wrong['Y2_Y1']=ratio
    wrong['classification']=np.where(wrong.expected.eq('-'),'区外误许可','区内未许可')
    assert wrong.fault.eq('1ph').all()
    exceptions.append(wrong)
    summary['CT'][str(ratio)]={'rows':len(m),'input_cases':len(normal),'inside_cases':int(normal.expected.ne('-').sum()),
      'trip_rows':int(fault.sum()),'min_trip_margin_A':float(m.loc[fault,'trip_margin_A'].min()),
      'min_hold_margin_A':float(m.loc[~fault,'hold_margin_A'].min()),'phasor_rows':len(checks['branches']),
      'blind_miss_rows':int((fault&m.trip_without_ground.eq(0)).sum()),
      'blind_false_rows':int((~fault&m.trip_without_ground.eq(1)).sum()),
      'blind_inside_denied':int(wrong.expected.ne('-').sum()),'blind_outside_permitted':int(wrong.expected.eq('-').sum())}
    for v in m[(m.point==m.zone)&m['sample'].eq('base')&m.resistance_ohm.eq(0)].itertuples():
        k=(v.state,v.limit,v.point,v.fault)
        margin[k]=min(margin.get(k,np.inf),v.trip_margin_A)
write('ct_counterexample',pd.concat(exceptions))

# Reconstruct sources from local and remote contacts independently of the PF status flags.
new=read(b/'pf_isolation_paths.json')
raw=frame(b/'pf_isolation_paths.csv').fillna('')
ids=['state','limit','bus','fault','variant']
check_counts(raw,96,ids)
assert len(new)==96
def feeds(case,snap,side):
    sw=snap['closed_switches_visible']
    assert not sw['BC10']
    generators=[('S1','ESS2')]
    if case['state'] in ('I01_2ESS','Iopen_ES2_ES4'):generators.append(('S2','ESS4'))
    return {source for bus,source in generators if (bus==side or sw['BC35']) and sw['C_'+source] and sw['REMOTE_C_'+source]}
report=[]
for n,x in enumerate(new):
    for col,ref in raw.iloc[n].items():
        assert x[col]==ref or (not isinstance(ref,str) and close(x[col],ref)),(n,col)
    k=(x['state'],x['limit'],x['bus'],{'LL':'2ph','LG':'1ph'}[x['fault']])
    assert close(x['phase_zone_margin_A'],margin[k])
    i,f,last=x['initial'],x['first'],x['final']
    first=split(x['initial_open']);alternate=split(x['alternate_open'])
    stuck=x['contact_refused']
    for snap,opens in [(i,set()),(f,first),(last,first|alternate)]:
        assert snap['rc_ldf']==0 and snap['valid_ldf']
        assert set(snap['open'])==opens
        assert snap['closed_switches_visible']=={key:0 if key in opens else val for key,val in i['closed_switches_visible'].items()}
        if stuck:assert snap['closed_switches_visible'][stuck]
        assert feeds(x,snap,x['bus'])==set(snap['sources'])
        assert bool(snap['sources'])==snap['energized']
        assert bool(feeds(x,snap,{'S1':'S2','S2':'S1'}[x['bus']]))==snap['healthy_bus_energized']
    assert i['energized'] and not last['energized'] and not last['sources']
    assert bool(alternate)==bool(f['sources'])
    assert x['all_required_contacts_open']==x['fault_section_off']==1
    assert x['healthy_section_live']==int(last['healthy_bus_energized'])
    base=.29 if x['variant']=='main_refusal_check' else .09
    assert close(x['first_transition_s'],base) and close(x['final_transition_s'],base+.25*bool(alternate))
    warn=[msg for msg in last['output'] if '警告' in msg]
    assert all('未供电' in msg for msg in warn)
    report.append({**{key:x[key] for key in ids},'source_row':n+2,'target_off':1,'alternate':x['alternate_open'],
      'budget_ms':round(1000*x['final_transition_s']),'healthy_before':int(i['healthy_bus_energized']),
      'healthy_after':int(last['healthy_bus_energized']),'healthy_lost':int(i['healthy_bus_energized'] and not last['healthy_bus_energized']),
      'final_ldf_warnings':'|'.join(warn),'zone_margin_A':x['phase_zone_margin_A']})
write('paths',report)
summary['external_paths']={'count':len(report),'by_variant':pd.DataFrame(report).groupby('variant').agg(
    count=('target_off','size'),isolated=('target_off','sum'),healthy_before=('healthy_before','sum'),
    healthy_after=('healthy_after','sum'),healthy_lost=('healthy_lost','sum'),alternate=('alternate',lambda x:(x!='').sum())).to_dict('index')}
# Reconstruct each phase sum from all RMS rows, accounting for kA to A scaling.
track(c/'s2_bus_relay.py')
def ms(t):return round(1000*t,6) if t is not None else None
waves=[];contacts=[]
for batch in ('pilot','pilot_archive_Yd','dsl_pilot_init','zero_delay','selective','one_mechanical_delay'):
    folder=c/batch
    rerun={}
    if (folder/'pfd_reimport.json').exists():
        imported=read(folder/'pfd_reimport.json')
        assert imported['imported_sha256']==sha(folder/'S2_native_87B_study.pfd')
        rerun=imported['cases']
        assert set(rerun)=={p.stem for p in folder.glob('*_R0.csv')}
    for file in sorted(folder.glob('*_R0.csv')):
        x=frame(file);j=read(file.with_suffix('.json'))
        is_dsl='id1' in x
        t=x.time_s
        assert np.isfinite(x).all().all() and t.is_monotonic_increasing and t.iloc[0]==0
        assert close(t.iloc[-1],1.2 if is_dsl else .58)
        assert t.diff().max()<.0005001
        assert not any(e['rc'] or e['errors'] for e in j['commands'])
        warns=[w for e in j['commands'] for w in e['warnings']]
        assert j['numerical_warnings']==0
        limit=1.1*25e3/(35*3**.5)
        peak=1000*x.loc[t>.5,['ESS2_'+p+'_A' for p in 'ABC']].max().max()
        assert peak<=limit and close(peak,j['peak_phase_current_A' if is_dsl else 'source_port_max_A']['ESS2'])
        keys=[k[:-4] for k in x if k.endswith('_A_A') and k.startswith(('S1_','S2_'))]
        assert len(keys)==13
        result={'version':batch,'case':file.stem,'rows':len(x),'end_s':t.iloc[-1],'ESS2_max_A':peak,'limit_A':limit,
          'warnings':len(warns),'warnings_text':'|'.join(warns).replace('\n',' '),'convergence_warnings':j['numerical_warnings']}
        at=(t-(.52 if is_dsl else .54)).abs().idxmin()
        result['measured_ms']=ms(t[at]-.5)
        for side,dsl in [('S1','id1'),('S2','id2'),('Check','idCheck')]:
            ps=[k for k in keys if (not k.endswith('_BC35') if side=='Check' else k.startswith(side+'_'))]
            vals=np.stack([abs(sum(x[k+'_'+ph+'_A']*np.exp(1j*np.deg2rad(x[k+'_'+ph+'_angle'])) for k in ps)) for ph in 'ABC'],axis=1).max(axis=1)*1000
            result[side+'_diff_A']=vals[at]
            assert close(vals[at],max(j['fault_zones' if is_dsl else 'measurement'][side]['difference_A']))
            if is_dsl:
                err=abs(x[dsl]*1000-vals).max()
                assert err<.001
                result[side+'_max_error_A']=err
        if is_dsl:
            def onset(condition):return t[condition].iloc[0]-.5 if condition.any() else None
            switches={k.removeprefix('closed_'):onset(x[k]<.5) for k in x if k.startswith('closed_')}
            trips={k:onset(x[k]>.5) for k in ['trip1','trip2','backup','failure']}
            assert j['input_study_events']==['Fault_'+j['point']+'.EvtShc']
            assert all(close(s,j['opens_s'][k]) for k,s in switches.items())
            assert all(close(s,j['on_s'][k]) for k,s in trips.items())
            inside=j['point']=='S2'
            assert {k for k,v in trips.items() if v is not None}==({'trip2'} if inside else set())
            actual={k:v for k,v in switches.items() if v is not None}
            assert set(actual)==({'C_ESS3','C_ESS4','C_PV3','C_PV4','BC35','T2H'} if inside else set())
            events={v['target'].removeprefix('CB_'):v['time_s']-.5 for v in j['generated_event_times']}
            assert set(actual)==set(events)
            if inside:assert x.S2_u1.iloc[-1]<.005 and x.S1_u1.iloc[-1]>.9 and x.L1_u1.iloc[-1]>.9
            strict=True
            for key,time in actual.items():
                assert x.loc[t>.5+time+1e-7,'closed_'+key].lt(.5).all()
                current=1000*x.loc[t>=.520,['S2_'+key+'_'+ph+'_A' for ph in 'ABC']].iloc[0].max()
                tested=batch not in ('zero_delay','one_mechanical_delay') or current>1
                meet=abs(time-.09)<=.005
                if tested:strict &= meet
                contacts.append(dict(version=batch,case=file.stem,contact=key,peak_near_20ms_A=current,
                    switch_event_ms=ms(events[key]),open_ms=ms(time),enforce_90ms=int(tested),within_5ms=int(meet)))
            if 'physical_timing_ok' in j:assert j['physical_timing_ok']==strict
            result.update(trip2_above_05_ms=ms(trips['trip2']),event_ms=ms(min(events.values(),default=None)),
                          BC35_open_ms=ms(switches['BC35']),T2H_open_ms=ms(switches['T2H']),open_count=len(actual),
                          S1_final=x.S1_u1.iloc[-1],S2_final=x.S2_u1.iloc[-1],L1_final=x.L1_u1.iloc[-1],
                          strict_timing=strict if inside else None,source_qualified=j.get('qualified'))
            if rerun:
                alt=rerun[file.stem]
                assert alt['first_inputs']==['EvtShc'] and close(alt['last_time_s'],1.2)
                assert not any(e['rc'] or e['errors'] for e in alt['commands'])
                for original,names in [(switches,'opened_contacts_s'),(trips,'trip_samples_s')]:
                    assert original.keys()==alt[names].keys()
                    assert all(close(v,alt[names][k]) for k,v in original.items())
                result.update(reimport_match=True,reimport_warning_count=sum(e['warning_count'] for e in alt['commands']))
        waves.append(result)
assert len(waves)==14
assert 'ComInc returned 2' in read(c/'dsl_pilot/summary.json')['cases'][0]['error']
summary['timeout']=read(c/'suite/attempt_limit.json')['status']
write('waves',waves)
write('contacts',contacts)
main=pd.DataFrame(waves)
primary=main[main.version.isin(['selective','one_mechanical_delay'])]
summary['RMS']={'all_files':len(main),'all_rows':int(main.rows.sum()),'main_files':len(primary),'main_rows':int(primary.rows.sum()),
 'raw_warnings':int(primary.warnings.sum()),'cases_warning_free':int(primary.warnings.eq(0).sum()),'reimport_matched':int(primary.reimport_match.sum()),
 'max_error_A':float(primary.filter(regex='max_error_A').max().max()),'init_failure_cases':1}
write('sources',[{'source_under_outputs':k,'sha256':v} for k,v in sorted(sources.items())])
(here/'s2_protect_summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
print(json.dumps(summary,ensure_ascii=False,indent=2))
