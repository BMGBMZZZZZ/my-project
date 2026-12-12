"""Regression against exported historical rows, not a substitute for native jobs."""
import csv, sys, json, tempfile, contextlib, io
from pathlib import Path
from collections import Counter
from unittest.mock import patch
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import series_jobs as j
import pf_start as runner
s=j.s
def run():
    keys,queue,plans=j.inputs()
    assert len(queue)==44 and sum(r['小时数'] for r in queue)==385440
    ref=j.v.js(HERE/'series_dry_run.json')
    assert ref==j.dry_run()
    result={'type':'historical/offline','native_calls':0,'inputs':len(keys),'queue':len(queue)}
    y='Y0010'
    base=j.v.W/'base_Y0010.csv'
    normal=j.audit(base,plans['B',y],'NONE')
    assert normal['points']==8760 and normal['above_22p5']==17
    result['historical_normal']=normal
    evidence=[]
    for event in s.EVENTS:
        for year in j.v.Y:
            for start in range(0,8760,j.CHUNK):
                path=j.v.W/f'n1_batched/{year}_{event}_{start:04}_{start+j.CHUNK-1:04}.csv'
                r=j.audit(path,plans['B',year][start:start+j.CHUNK],event)
                meta=j.v.js(path.with_suffix('.json'))
                assert meta['code']==0 and meta['n_errors']==0 and meta['n_native_rows']==j.CHUNK
                evidence.append(r)
    assert len(evidence)==80
    out={k:sum(r[k] for r in evidence) for k in ('points','above_22p5','reverse','lost','above_nameplate')}
    assert list(out.values())==[175200,286,31164,35040,10040]
    result['historical_n1']=out
    result['n1_chunks']=len(evidence)
    result['n1_meters']=dict(Counter(a['pcc'] for a in evidence))
    pcc=HERE/'screen'
    baseline=s.read(pcc/'PCC_原超限316点.csv')
    todo=s.read(pcc/'PCC_B候选事故复验51时刻.csv')
    remain=[a for a in baseline if a['B_超限']=='1']
    assert len(baseline)==316 and len(remain)==226
    assert len(todo)==51 and sum(int(a['需核事故数']) for a in todo)==226
    assert {(a['年度'],int(a['小时']),a['事件']) for a in remain}=={(a['年度'],int(a['小时']),ev) for a in todo for ev in a['事故清单'].split(' | ')}
    result['screen_B']={'events':len(remain),'hours':len(todo),'meter':dict(Counter(a['实际并网点'] for a in remain))}
    ac=j.v.js(HERE/'ac/normal_ac_summary.json')
    assert ac['normal_runs']==35040 and ac['historical_points']==17520
    for year,exp in zip(j.v.Y,[13,17]):
        r=ac['years'][year]
        assert r['A']['above_22p5_mw']==exp and r['B']['above_22p5_mw']==0
        assert abs(r['B']['minimum_margin_kw']-4.37011)<.001
        assert r['base_comparison']['max_p_mw']<.00005
    delta=s.read(HERE/'ac/normal_ac_changed.csv')
    assert len(delta)==65
    assert {(a['year'],a['hour']) for a in delta if a['pf_over_22p5']=='True'}=={(a['年度'],a['小时']) for a in baseline if a['事件']=='NONE'}
    result['AC_estimate_points']=ac['normal_runs']
    result['AC_estimate_min_margin_kW']=min(r['B']['minimum_margin_kw'] for r in ac['years'].values())
    # Test parsing and deliberate data corruption in a temporary test folder only.
    with tempfile.TemporaryDirectory(dir=HERE,prefix='qa_') as tmp:
        top=Path(tmp)
        (top/'series').mkdir()
        path=top/'series/B_Y0010_NONE.csv'
        with base.open(encoding='utf-8-sig',newline='') as f:
            rd=csv.DictReader(f)
            records=[next(rd) for _ in range(355)]
        for h in (342,354):
            records[h]['source_pcc_mw']=plans['B',y][h]['source_pcc_mw']
        def fixture():
            with path.open('w',encoding='utf8',newline='') as f:
                w=csv.DictWriter(f,list(records[0]))
                w.writeheader()
                w.writerows(records)
        fixture()
        with contextlib.redirect_stdout(io.StringIO()): check=runner.validate_pilot(top)
        assert check['first_unchanged']==342
        invalid=0
        for h,k,val in [(20,'pcc_p_mw','500'),(44,'timestamp','bad'),(354,'source_pcc_mw','0')]:
            original=records[h][k]
            records[h][k]=val
            fixture()
            try:runner.validate_pilot(top)
            except RuntimeError:invalid+=1
            records[h][k]=original
        assert invalid==3
        result['pilot_parser_rejected_tests']=invalid
        with contextlib.redirect_stdout(io.StringIO()),patch.object(runner,'preflight',return_value={'all_readable':False,'python_ok':True,'files':[]}),patch.object(runner,'run_one') as run_one:
            try:runner.run('all',top)
            except RuntimeError:pass
            else:raise AssertionError('readability gate')
            assert not run_one.called
        with contextlib.redirect_stdout(io.StringIO()),patch.object(runner,'preflight',return_value={'all_readable':True,'python_ok':True,'files':[]}),patch.object(runner,'run_one',side_effect=lambda root,job:{'outputs':[],'points':355 if job=='pilot' else 87600 if job.endswith('n1') else 8760}) as test:
            runner.run('all',top)
            assert test.call_count==9 and j.v.js(top/'completed.json')['production_points']==385440
        result['mock_job_counts_checked']=True
    result['status']='offline_regression_passed'
    return result
if __name__=='__main__':
    if not __debug__:raise RuntimeError('Run without -O')
    data=run()
    j.s.put(HERE/'regression.json',data)
    print(json.dumps(data,ensure_ascii=False,indent=2))
