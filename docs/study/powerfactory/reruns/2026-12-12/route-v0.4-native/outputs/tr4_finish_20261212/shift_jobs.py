"""TR4 2026-12-12. CLI only validates inputs. run_jobs needs a caller-owned, empty PF workspace."""
from pathlib import Path
import csv, json, sys, math
from datetime import datetime
HERE = Path(__file__).resolve().parent
CLOSE = HERE.parent / 'tr4_closeout_20261212'
sys.path.insert(0, str(CLOSE))
import validate_updates as v
s = v.s
import n1_batched as q
if not __debug__:
    raise RuntimeError('No -O')
EVENTS = {'NONE': 'T4-M19', **s.EVENTS}
CHUNK = 2190
SHIFT = HERE/'05_试算逐时调度.csv'
SHIFT_SHA = '437ec5ffd98017c161d57cf78eb3065275c523ea9241893415a6ca7dc2c58d08'
REFERENCE = v.W/'base_Y0010.csv'
REFERENCE_SHA = '2739cccd7ca571b056d2aea13a438ea647198e5b67c2cb05a6012fb43111ece8'
PILOT = {342:(2.177,16.823),343:(20.9407,0.2296),354:(21.313,2.177)}

def check(ok, *detail):
    if not ok:
        raise RuntimeError(detail)

PILOT52 = {342:(2.181,16.819),343:(20.9447,.2256),354:(21.309,2.181)}
PILOTS = {50:PILOT,52:PILOT52}
SHIFT52 = HERE/'05_B52逐时调度.csv'
EDITS52 = HERE/'acn1/B52_changes.csv'
CHECK52 = HERE/'acn1/B52_check.csv'
EXTRA52 = ((SHIFT52,'119c5989459f41a37eba4ac6a384f9bebbbf3ec0a8e2a373f1dfe6ef68b6a769'),
           (EDITS52,'8b4c2da8296a0270692eb354c65e83524b7818de672dd4cb90d5fba5d97743ab'),
           (CHECK52,'81aff66f29540bcbfedacced1f8b033ccbc2cd688aff2355b544634b63e2cb26'))

def digest(buffer=50):
    check(buffer in PILOTS,'buffer',buffer)
    d = {str(f.relative_to(s.ROOT)): s.sha(f) for f in s.FILES}
    check(d == v.js(v.W/'input_basis_base.json')['source'], 'base input hash')
    original = {r['文件']:r['SHA256'] for r in s.read(CLOSE/'00_文件校验.csv')}
    for f in ('soc_check_plan.csv','validate_updates.py'):
        h = s.sha(CLOSE/f)
        check(h == original[f], 'candidate input hash', f)
        d[f] = h
    for p in (s.REPLAY,Path(s.__file__),Path(q.__file__),*sorted((s.HANDOVER/'build').glob('*.csv'))):
        d[str(p.relative_to(s.ROOT))] = s.sha(p)
    for p,h in ((SHIFT,SHIFT_SHA),(REFERENCE,REFERENCE_SHA)) + (EXTRA52 if buffer==52 else ()):
        observed=s.sha(p)
        check(observed==h,'shift or regression input hash',p)
        d[str(p.relative_to(s.ROOT))]=observed
    return d

def expected_ref(ev):
    return 'GRID_35_NEW' if ev == 'BUSFAULT_BUS_LOAD_35_I' else 'GRID_35_MINE'

def reconstruct_b52(profile,ref):
    '''Expand sparse changes, validate the complete annual energy trajectory and control totals.'''
    basis=s.read(SHIFT)
    edits=s.read(EDITS52)
    audits=s.read(CHECK52)
    delta={(r['year'],int(r['hour'])):r for r in edits}
    check(len(delta)==len(edits)==99 and list(delta)==sorted(delta),'B52 edit order or duplicates')
    check(len(ref)==len(basis)==17520 and [r['year'] for r in audits]==list(v.Y),'B52 years')
    seen=set()
    full=[]
    for i,y in enumerate(v.Y):
        soc=.50
        ends=[]
        d50,d52,orig=set(),set(),set()
        energy50=energy52=0.
        for h,row in enumerate(profile[y]):
            j=i*8760+h
            b,a=ref[j],basis[j]
            key=(y,h)
            check(row['series']==y and row['hour']==h and all((x['year'],int(x['hour']))==key for x in (a,b)),key,'clock')
            edit=delta.get(key)
            prev=soc
            base=float(b['B_bess_mw'])
            step=float(edit['B52_change_mw']) if edit else 0.
            prev_step=float(a['delta_vs_B_MW'])
            e=round(base+step,9)
            p=round(float(b['B_grid_mw'])-step,9)
            soc-=(e/.938 if e>0 else e*.938)/400
            ends.append(soc)
            if abs(base-float(b['bess_mw']))>1e-8: orig.add(h)
            if abs(prev_step)>1e-8: d50.add(h)
            energy50+=max(0.,prev_step)
            energy52+=max(0.,step)
            if edit:
                seen.add(key)
                d52.add(h)
                check(abs(step)>1e-8 and step*prev_step>0,key,'B52 direction')
                values=dict(B_bess_mw=base,B50_change_mw=prev_step,B52_bess_mw=e,
                            B52_grid_mw=p,B52_soc_start=prev,B52_soc_end=soc)
                check(all(abs(float(edit[k])-u)<1e-9 for k,u in values.items()),key,'B52 edit mismatch')
            full.append(dict(year=y,hour=h,timestamp=row['timestamp'],delta_vs_B_MW=step,
                             grid_MW=p,bess_MW=e,SOC_start=round(prev,10),SOC_end=round(soc,10)))
        check(len(ends)==8760 and d52==d50,'B52 hours',y)
        totals=dict(B_changes=len(orig),B50_changes=len(d50),B52_changes=len(d52),union_h=len(orig|d52),
                    B50_shift_mwh=energy50,B52_shift_mwh=energy52,B52_SOC_min=min(ends),
                    B52_SOC_max=max(ends),B52_SOC_end=soc)
        for key,val in totals.items():
            check(abs(val-float(audits[i][key]))<1e-9,'B52 control total',y,key,val,audits[i][key])
    check(seen==set(delta),'unmatched B52 hours')
    return full


def inputs(buffer=50):
    hashes = digest(buffer)
    pilot = PILOTS[buffer]
    profile,_=s.profiles()
    source=s.read(SHIFT52 if buffer==52 else SHIFT)
    ref=s.read(CLOSE/'soc_check_plan.csv')
    check(len(source)==len(ref)==17520,'row count')
    if buffer==52:
        expanded=reconstruct_b52(profile,ref)
        for a,b in zip(source,expanded):
            check(a=={k:str(val) for k,val in b.items()},'B52 reconstruction mismatch',b['year'],b['hour'])
    plans,queue={},[]
    for idx,y in enumerate(v.Y):
        jobs=[]
        soc=.50
        sum_delta=0.
        changes=[]
        check(len(profile[y])==8760,'profile',y)
        for h,row in enumerate(profile[y]):
            k=8760*idx+h
            a,b=source[k],ref[k]
            check(row['series']==y and row['hour']==h and all(z['year']==y and int(z['hour'])==h for z in (a,b)),y,h,'order')
            p,e,start,end,delta=[float(a[f]) for f in ('grid_MW','bess_MW','SOC_start','SOC_end','delta_vs_B_MW')]
            check(0<=p<=22.4500001 and abs(e)<=100.0000001,y,h,'powers')
            check(abs(p+delta-float(b['B_grid_mw']))<1e-7 and abs(e-delta-float(b['B_bess_mw']))<1e-7,y,h,'shift')
            check(abs(start-soc)<1.1e-9 and .2999999<=end<=.9500001,y,h,'SOC')
            soc-=(e/.938 if e>0 else e*.938)/400
            check(abs(end-soc)<1.1e-9,y,h,'integrated SOC',soc,end)
            u=dict(row,source_soc=end,source_pcc_mw=p,GRID_35_MINE_p_mw=p)
            for name in s.BESS: u[name+'_p_mw']=e/4
            cols=[c for c in u if c.endswith('_p_mw')]
            check(len(cols)==18 and abs(sum(u[c] for c in cols))<2e-6,y,h,'power balance')
            if abs(p-row['source_pcc_mw'])>1e-7: changes.append(h)
            if y=='Y0010' and h in pilot:
                check(abs(p-pilot[h][0])<1e-7 and abs(e-pilot[h][1])<1e-7,'pilot',h)
            sum_delta+=delta
            jobs.append(u)
        check(abs(sum_delta)<1e-6 and abs(soc-float(b['B_soc_end']))<1e-6,y,'energy')
        if y=='Y0010': check([h for h in changes if h<355]==list(pilot),'changed pilot points')
        plans['SHIFT',y]=jobs
        for ev,m in EVENTS.items():
            queue.append(dict(scenario='SHIFT',buffer_kw=buffer,year=y,event=ev,mode=m,hours=len(jobs),changed_vs_original=len(changes)))
    check(len(queue)==22 and len({(a['year'],a['event']) for a in queue})==22,'queue')
    actions = {(r['mode_id'],r['event_id']):r for r in s.read(s.HANDOVER/'post_actions.csv') if r['step']=='1'}
    for ev,m in EVENTS.items():
        a = actions[m,ev]
        check(a['allowed']=='1' and a['references_after']==expected_ref(ev),ev,a)
    for key, rows in plans.items():
        check(len(rows)==8760 and all(r['hour']==h and r['state']=='G' and r['GEN_A_p_mw']==0 and
              r['GEN_B_p_mw']==0 and r['source_bess_online']==1 for h,r in enumerate(rows)),key,'state')
    return hashes, queue, plans

def dry_run(buffer=50):
    hashes, queue, plans = inputs(buffer)
    return dict(status='offline_inputs_verified',buffer_kw=buffer,native_runs=0,series=len(queue),hours=sum(r['hours'] for r in queue),
                base_method='D4 ComLdf, chronological capacitor state, native OLTC',
                n1_method='ComStatsim, original 2190 h batches',queue=queue,
                expected_pcc={ev:expected_ref(ev) for ev in EVENTS},
                pilot=[dict(hour=r['hour'],bess_mw=sum(r[n+'_p_mw'] for n in s.BESS),scheduled_mw=r['source_pcc_mw'],
                            soc_end=r['source_soc']) for r in plans['SHIFT','Y0010'][:355] if r['hour'] in PILOTS[buffer]],
                digests=hashes)

def topology(st, ev):
    expected = dict(st.flags['switches'])
    for suf in ('I','II'):
        tr = 'TR_MAIN_'+suf
        if st.o[tr].outserv or not expected['SW_'+tr+'_HV']:
            if st.mode in ('T4-M22','T4-M23'):
                expected['SW_'+tr+'_LV'] = False
    actual = {n:int(st.o[n].GetAttribute(s.F['switch_closed'])) for n in expected}
    check(actual==expected,ev,'switches',[(n,actual[n],a) for n,a in expected.items() if actual[n]!=a])
    check(st.last['topology_allowed'] and st.last['references']==[expected_ref(ev)],ev,st.last)
    check([n for n in s.GRID if not st.o[n].outserv]==[expected_ref(ev)],ev,'reference')
    check(st.app.GetActiveScenario()==st.owned_scenario,ev,'active scenario')
    return actual

def base(ctx,pf,mode,rows,path):
    st=s.ControlledState(ctx)
    stream=s.Stream(path)
    caps={}
    try:
        s.prepared(st,mode,rows[0],'NONE')
        states=topology(st,'NONE')
        s.put(path.with_suffix('.switches.json'),states)
        with path.with_suffix('.issues.jsonl').open('x',encoding='utf8') as diag:
            for i,r in enumerate(rows):
                if i: s.write_dispatch(st,r)
                key=dict(series=r['series'],mode=mode['mode_id'],event='NONE',hour=r['hour'],timestamp=r['timestamp'])
                solve,calls=s.native_solver(st,pf,diag,key)
                ok,changes,caps=s.grid_solve(st,solve,caps,s.GRID)
                check(ok and bool(st.app.IsLdfValid()),key,'invalid ComLdf')
                z=s.measure(st,r,True,s.GRID,True)
                check(z['pcc_ids']==expected_ref('NONE') and z['dead_main']==0,key,'normal topology')
                check(abs(z['bess_total_p_mw']-sum(r[n+'_p_mw'] for n in s.BESS))<.0005,key,'BESS P')
                for obj,field in [(n,'solved_tap') for n in ('TR_MAIN_I','TR_MAIN_II')]+[(n,'solved_shunt_steps') for n in s.CAPS]:
                    z[obj+'_'+field]=s.numeric(st.o[obj],s.F[field])
                stream.add(dict(**key,native_valid=1,topology_allowed=1,native_calls=len(calls),
                                source_soc=r['source_soc'],source_pcc_mw=r['source_pcc_mw'],**changes,**z))
                if i==0 or (i+1)%250==0 or i+1==len(rows):
                    topology(st,'NONE')
                    diag.flush()
                    print(path.name,i+1,len(rows),z['pcc_p_mw'],flush=True)
    finally:
        stream.close()
        st.close()

def audit(path, rows, ev):
    data=s.read(path)
    check(len(data)==len(rows),path,len(data))
    for z,r in zip(data,rows):
        check(z['native_valid']=='1' and z['topology_allowed']=='1' and z['pcc_ids']==expected_ref(ev) and
              z['mode']==EVENTS[ev] and z['event']==ev and z['series']==r['series'] and
              int(z['hour'])==r['hour'] and z['timestamp']==r['timestamp'] and math.isfinite(float(z['pcc_p_mw'])),path,r['hour'])
    p=[float(z['pcc_p_mw']) for z in data]
    return dict(file=path.name,points=len(data),method='ComLdf' if ev=='NONE' else 'ComStatsim',
                pcc=expected_ref(ev),pcc_peak_mw=max(p),peak_hour=rows[p.index(max(p))]['hour'],
                above_22p5=sum(a>22.500001 for a in p),reverse=sum(a<-.001 for a in p),
                lost=sum(float(z['unsupplied_load_mw'])>1.e-5 for z in data),
                above_nameplate=sum(int(z['branches_above_nameplate'])>0 for z in data),
                voltage_out=sum(int(z['low_main_count'])+int(z['high_main_count'])>0 for z in data),
                sha256=s.sha(path))

def run_jobs(app,pf,out_dir,scenario='SHIFT',years=('Y0010',),kind='pilot',events=None,pilot_end=354,buffer=50):
    """Caller verifies isolated, disposable connection. This function imports the frozen PFD exactly once."""
    years=(years,) if isinstance(years,str) else tuple(years)
    events=tuple(s.EVENTS) if events is None else ((events,) if isinstance(events,str) else tuple(events))
    check(scenario=='SHIFT' and kind in ('pilot','base','n1','all') and pilot_end==354 and (kind!='pilot' or years==('Y0010',)),'options')
    check(years and len(set(years))==len(years) and set(years)<=set(v.Y),years)
    check(len(set(events))==len(events) and set(events)<=set(s.EVENTS) and (events or kind in ('pilot','base')),events)
    run=Path(out_dir).resolve()/'series'
    run.mkdir(exist_ok=False,parents=True)
    exports=run/'scratch'
    exports.mkdir()
    hashes,queue,plans=inputs(buffer)
    check(not app.GetCurrentUser().GetContents('*.IntPrj',1),'workspace not empty')
    s.put(run/'inputs.json',dict(scenario=scenario,buffer_kw=buffer,years=years,kind=kind,events=events,pilot_end=pilot_end,
                                 source=hashes,workspace=app.GetWorkspaceDirectory()))
    project,study=s.activate(app)
    iface=s.Interface(s.REPLAY)
    iface.data['paths'].update(exports=str(exports),handover=str(s.HANDOVER),workspace=app.GetWorkspaceDirectory())
    ctx=s.Context('pkg3',iface,app)
    modes={r['mode_id']:r for r in ctx.read('modes.csv')}
    done=[]
    if kind in ('pilot','base','all'):
        for y in years:
            rows=plans[scenario,y][:(pilot_end+1 if kind=='pilot' else 8760)]
            path=run/f'{scenario}_{y}_NONE.csv'
            base(ctx,pf,modes['T4-M19'],rows,path)
            done.append(audit(path,rows,'NONE'))
            s.put(run/'progress.json',done)
    if kind in ('n1','all'):
        qds=ctx.cmd('quasi_dynamic')
        native=q.native_settings(ctx,'pkg3')
        for ev in events:
            m=s.EVENTS[ev]
            for y in years:
                st=s.ControlledState(ctx)
                for start in range(0,8760,CHUNK):
                    rows=plans[scenario,y][start:start+CHUNK]
                    path=run/f'{scenario}_{y}_{ev}_{start:04}_{start+len(rows)-1:04}.csv'
                    try:
                        s.prepared(st,modes[m],rows[0],ev)
                        s.put(path.with_suffix('.switches.json'),topology(st,ev))
                        for child in qds.GetContents('*.'+ctx.iface.v('commands.load_flow'),1):
                            for attr in q.CONTROLS:
                                q.checked(child,s.F[attr],st.ldf.GetAttribute(s.F[attr]))
                        q.execute_chunk(ctx,pf,st,study,qds,rows,native,m,ev,path)
                        meta=v.js(path.with_suffix('.json'))
                        check(meta['code']==0 and meta['n_errors']==0 and meta['n_native_rows']==len(rows),meta)
                        topology(st,ev)
                        done.append(dict(**audit(path,rows,ev),warnings=meta['n_warnings']))
                        s.put(run/'progress.json',done)
                        print(path.name,done[-1]['points'],'valid',flush=True)
                    finally:
                        st.close()
    check(digest(buffer)==hashes,'source digest changed')
    result=dict(status='completed',scenario=scenario,buffer_kw=buffer,kind=kind,points=sum(r['points'] for r in done),outputs=done)
    s.put(run/'report.json',result)
    return result

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--buffer',type=int,choices=(50,52),default=50)
    result=dry_run(parser.parse_args().buffer)
    print(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False))
