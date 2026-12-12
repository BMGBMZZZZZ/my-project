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

def check(ok, *detail):
    if not ok:
        raise RuntimeError(detail)

def digest():
    d = {str(f.relative_to(s.ROOT)): s.sha(f) for f in s.FILES}
    check(d == v.js(v.W/'input_basis_base.json')['source'], 'base input hash')
    original = {r['文件']:r['SHA256'] for r in s.read(CLOSE/'00_文件校验.csv')}
    for f in ('soc_check_plan.csv','soc_check_A34.csv','soc_check_B65.csv','validate_updates.py'):
        h = s.sha(CLOSE/f)
        check(h == original[f], 'candidate input hash', f)
        d[f] = h
    for p in (s.REPLAY,Path(s.__file__),Path(q.__file__),*sorted((s.HANDOVER/'build').glob('*.csv'))):
        d[str(p.relative_to(s.ROOT))] = s.sha(p)
    return d

def expected_ref(ev):
    return 'GRID_35_NEW' if ev == 'BUSFAULT_BUS_LOAD_35_I' else 'GRID_35_MINE'

def inputs():
    hashes = digest()
    queue, plans = v.plan()
    actions = {(r['mode_id'],r['event_id']):r for r in s.read(s.HANDOVER/'post_actions.csv') if r['step']=='1'}
    for ev,m in EVENTS.items():
        a = actions[m,ev]
        check(a['allowed']=='1' and a['references_after']==expected_ref(ev),ev,a)
    for key, rows in plans.items():
        check(len(rows)==8760 and all(r['hour']==h and r['state']=='G' and r['GEN_A_p_mw']==0 and
              r['GEN_B_p_mw']==0 and r['source_bess_online']==1 for h,r in enumerate(rows)),key,'state')
    return hashes, queue, plans

def dry_run():
    hashes, queue, plans = inputs()
    changed = {v1:{(r['series'],int(r['hour'])) for r in s.read(CLOSE/f)} for v1,f in
               [('A','soc_check_A34.csv'),('B','soc_check_B65.csv')]}
    over = s.read(CLOSE/'soc_check_PCC_excess.csv')
    counts = {}
    for key in 'AB':
        for label in ('base','n1'):
            points = [(r['year'],int(r['hour'])) for r in over if (r['event']=='NONE')==(label=='base')]
            counts[key+'_'+label] = dict(original=len(points),same_hour_changed=sum(u in changed[key] for u in points))
    return dict(status='offline_inputs_verified',native_runs=0,series=len(queue),hours=sum(r['小时数'] for r in queue),
                base_method='D4 ComLdf, continuous chronological capacitor state, native OLTC',
                n1_method='ComStatsim, original 2190 h batches',changed={k:len(a) for k,a in changed.items()},
                baseline_over_22p5_overlap=counts,expected_pcc={ev:expected_ref(ev) for ev in EVENTS},
                pilot=[dict(hour=r['hour'],bess_mw=sum(r[n+'_p_mw'] for n in s.BESS),scheduled_mw=r['source_pcc_mw'],
                            soc_end=r['source_soc']) for r in plans['B','Y0010'][:355] if ('Y0010',r['hour']) in changed['B']],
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

def run_jobs(app,pf,out_dir,scenario='B',years=('Y0010',),kind='pilot',events=None,pilot_end=354):
    """Caller verifies isolated, disposable connection. This function imports the frozen PFD exactly once."""
    years=(years,) if isinstance(years,str) else tuple(years)
    events=tuple(s.EVENTS) if events is None else ((events,) if isinstance(events,str) else tuple(events))
    check(scenario in ('A','B') and kind in ('pilot','base','n1','all') and 0<=pilot_end<8760,'options')
    check(years and len(set(years))==len(years) and set(years)<=set(v.Y),years)
    check(len(set(events))==len(events) and set(events)<=set(s.EVENTS) and (events or kind in ('pilot','base')),events)
    run=Path(out_dir).resolve()/'series'
    run.mkdir(exist_ok=False,parents=True)
    exports=run/'scratch'
    exports.mkdir()
    hashes,queue,plans=inputs()
    check(not app.GetCurrentUser().GetContents('*.IntPrj',1),'workspace not empty')
    s.put(run/'inputs.json',dict(scenario=scenario,years=years,kind=kind,events=events,pilot_end=pilot_end,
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
    check(digest()==hashes,'source digest changed')
    result=dict(status='completed',scenario=scenario,kind=kind,points=sum(r['points'] for r in done),outputs=done)
    s.put(run/'report.json',result)
    return result

if __name__=='__main__':
    result=dry_run()
    path=HERE/'series_dry_run.json'
    if path.exists():
        path=HERE/('series_dry_run_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.json')
    s.put(path,result)
    print('offline only',path,result['hours'],result['pilot'])
