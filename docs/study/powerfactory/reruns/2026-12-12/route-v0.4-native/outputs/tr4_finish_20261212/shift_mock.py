import os, sys, json, csv, io, tempfile, contextlib, itertools
from pathlib import Path
from unittest import mock
sys.path.insert(0,str(Path(__file__).resolve().parent))
import shift_jobs as j, shift_start as r

def check(val):
    if not val: raise AssertionError('mock regression')

def rejected(func):
    try:func()
    except RuntimeError:return
    raise AssertionError('rejection expected')

def test(t,b):
    z=j.dry_run(b)
    check(z['buffer_kw']==b and z['series']==22 and z['hours']==192720)
    check(len(z['digests'])==(25 if b==50 else 28))
    expected=['pilot','SHIFT-Y0010-base','SHIFT-Y0010-n1','SHIFT-Y0001-base','SHIFT-Y0001-n1']
    def fake(root,job,buf):
        check(buf==b)
        return dict(points=355 if job=='pilot' else 87600 if job.endswith('n1') else 8760,outputs=[dict(file='mock')])
    flags=[] if b==50 else ['--buffer','52']
    with mock.patch.object(r,'preflight',return_value=dict(all_readable=True,python_ok=True)),mock.patch.object(r,'run_one',side_effect=fake) as run:
        for mode in ['pilot','all']:
            run.reset_mock()
            with mock.patch.object(sys,'argv',['shift_start.py',mode]+flags):
                check(r.main()==0)
            check([c.args[1] for c in run.call_args_list]==(expected if mode=='all' else ['pilot']))
            root=run.call_args.args[0]
            report=json.loads(r.read(root/'completed.json'))
            check(root.parent==r.run_base(b) and report['buffer_kw']==b and report['production_points']==(192720 if mode=='all' else 0))
    with mock.patch.object(r,'occupied',return_value=[]),mock.patch.object(r.subprocess,'Popen',side_effect=RuntimeError('mock only')) as pop:
        rejected(lambda:r.run_one(root,'pilot',b))
        cmd=pop.call_args.args[0]
        check(cmd[-2:]==['--buffer',str(b)])
    with mock.patch.object(sys,'argv',cmd[3:]),mock.patch.object(r,'engine_child') as fakechild:
        r.main()
        fakechild.assert_called_once_with(root/'pilot','pilot',b)
        sys.argv[-1]=str(102-b)
        rejected(r.main)
    target=root/'pilot'/'series'
    target.mkdir()
    with j.REFERENCE.open(encoding='utf-8-sig',newline='') as f:
        old=list(itertools.islice(csv.DictReader(f),355))
    for h,(p,e) in j.PILOTS[b].items():
        old[h].update(source_pcc_mw=p,bess_total_p_mw=e)
    with (target/'SHIFT_Y0010_NONE.csv').open('w',encoding='utf8',newline='') as f:
        wr=csv.DictWriter(f,fieldnames=list(old[0]));wr.writeheader();wr.writerows(old)
    check(r.validate_pilot(root/'pilot',b)['buffer_kw']==b)
    rejected(lambda:r.validate_pilot(root/'pilot',102-b))
    if b==52:
        with mock.patch.object(j,'EXTRA52',((j.SHIFT52,'bad'),)):
            rejected(lambda:j.digest(b))
    check('powerfactory' not in sys.modules)

if __name__=='__main__':
    with tempfile.TemporaryDirectory(dir=Path(os.environ['USERPROFILE'])/'AppData/Local/Temp') as folder, contextlib.redirect_stdout(io.StringIO()), mock.patch.object(r,'HERE',Path(folder).resolve()),mock.patch.object(r,'engine_child',side_effect=AssertionError('no engine')),mock.patch.object(r.subprocess,'Popen',side_effect=AssertionError('no subprocess')):
        for buf in [50,52]: test(Path(folder),buf)
    print('B50/B52 input, CLI, job order, mocked child, pilot and rejection checks passed. No PF started.')
