"""TR4 PowerFactory local test, isolated workspace, then optional serial verification.
Default: only examine readability and input hashes. Does not change system settings.
"""
import argparse, csv, datetime, hashlib, io, json, locale, os, platform, struct, math
import subprocess, sys, time, traceback, tempfile
from pathlib import Path
HERE=Path(__file__).resolve().parent
ROOT=HERE.parent.parent
CLOSE=ROOT/'outputs'/'tr4_closeout_20261212'
PF=Path(os.environ.get('PF_ROOT', os.path.join(os.environ.get('ProgramFiles', '.'), 'DIgSILENT', 'PowerFactory 2024'))).resolve()
BIND=PF/'Python/3.10'/'powerfactory.pyd'
PFD=ROOT/'outputs/tr4_archive/TR4-PF-v0.11-2026-12-11/inputs/T4/TR4_T4_PF2024_IEC018.pfd'
STEP5=ROOT/'outputs/tr4_full_closure_20261211/step5'
SCRIPTS=ROOT/'TR4_T4_my-project/docs/study/powerfactory/scripts'
YEARS=('Y0001','Y0010')
def require(flag,*detail):
    if not flag: raise RuntimeError(detail)
def stamp(): return datetime.datetime.now().astimezone().isoformat(timespec='seconds')
def read(p): return p.read_text('utf-8-sig')
def save(p,value):
    part=p.with_suffix('.writing')
    part.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
    part.replace(p)
def hashfile(p):
    h=hashlib.sha256()
    with p.open('rb') as f:
        for block in iter(lambda:f.read(1048576),b''): h.update(block)
    return h.hexdigest()
def preflight(project=ROOT,buffer=50):
    files=[PF/'PowerFactory.exe',BIND,PF/'digapi.dll',PF/'PowerFactory.ini',PF/'PowerFactory_logging.ini',
           PF/'DB/workspace.zip', PF/'DB/System.dz',PF/'DB/Library.db', PF/'DB/Configuration.dz']
    for p in (PFD,STEP5/'step5_native.py',STEP5/'n1_batched.py',SCRIPTS/'controlled_state.py',
              SCRIPTS/'controlled_native_interface.json',CLOSE/'validate_updates.py',
              CLOSE/'soc_check_plan.csv',CLOSE/'00_文件校验.csv',HERE/'05_试算逐时调度.csv',
              STEP5/'base_Y0010.csv',HERE/'shift_jobs.py'):
        files.append(project/p.relative_to(ROOT))
    if buffer==52:
        files.extend(project/(HERE.relative_to(ROOT))/f for f in ('05_B52逐时调度.csv','acn1/B52_changes.csv','acn1/B52_check.csv'))
    rec=[]
    for path in files:
        item=dict(file=str(path),readable=False)
        try:
            with path.open('rb') as stream:
                if not stream.read(1): raise RuntimeError('empty file')
            item['readable']=True
            if path.name=='powerfactory.pyd' or path.suffix.lower()=='.pfd': item['sha256']=hashfile(path)
        except OSError as ex:
            item.update(error=ex.__class__.__name__,errno=ex.errno,winerror=getattr(ex,'winerror',None))
        rec.append(item)
    version_ok=sys.version_info[:2]==(3,10) and struct.calcsize('P')==8 and __debug__
    return dict(time=stamp(),python=platform.python_version(),bits=8*struct.calcsize('P'),executable=sys.executable,
                installation=str(PF),python_ok=version_ok,files=rec,all_readable=all(k['readable'] for k in rec),
                source_root=str(project),native_started=False)
def occupied():
    """Check for use of the single seat. Only inspect image names and module membership."""
    names=[]
    for filters in (['/fi','imagename eq PowerFactory.exe'],['/m','powerfactory.pyd'],['/m','digapi.dll']):
        cp=subprocess.run(['tasklist.exe',*filters,'/fo','csv','/nh'],capture_output=True,timeout=20)
        require(cp.returncode==0,'无法确认 PowerFactory 进程占用',cp.returncode)
        text=cp.stdout.decode(locale.getpreferredencoding(False),errors='replace').strip()
        for line in text.splitlines():
            if line.startswith('"'):
                row=next(csv.reader([line]))
                if len(row)>1:names.append([row[0],row[1]])
            elif not line.startswith(('INFO:','信息:','信息：','资讯:','資訊:')):
                raise RuntimeError('无法核对进程占用，未启动 PF')
    return names
def engine_child(folder,mode,buffer=50):
    """Imported only in a brand new child. Never open or write a default project."""
    def stage(name,**data):
        save(folder/'phase.json',dict(stage=name,time=stamp(),**data))
        print(stamp(),name,flush=True)
    allowed=['probe','pilot']+[f'SHIFT-{y}-{k}' for y in YEARS for k in ('base','n1')]
    require(mode in allowed,'unexpected worker mode')
    if mode!='probe':
        sys.path.insert(0,str(HERE))
        from shift_jobs import digest
        approved=json.loads(read(folder.parent/'input_check.json'))
        require(approved['buffer_kw']==buffer and digest(buffer)==approved['digests'],'worker inputs changed')
    stage('loading')
    sys.path.insert(0,str(BIND.parent))
    os.environ['PATH']=str(PF)+os.pathsep+os.environ['PATH']
    os.environ['POWERFACTORY_HOME']=str(PF)
    db=folder/'db'
    db.mkdir(exist_ok=False)
    with os.add_dll_directory(str(PF)):
        import powerfactory as engine
        require(Path(engine.__file__).resolve()==BIND,'Unexpected Python binding')
        flags=f'/general.workspacedirectory "{db}"'
        stage('GetApplicationExt',command=flags)
        start=time.monotonic()
        app=engine.GetApplicationExt(None,None,flags)
        require(app is not None,'PF did not return an application')
        returned=Path(app.GetWorkspaceDirectory()).resolve()
        require(returned==db.resolve(),'Workspace does not match the isolated folder',str(returned))
        names=[p.loc_name for p in app.GetCurrentUser().GetContents('*.IntPrj',1)]
        require(not names and not app.GetActiveProject(),'Workspace not empty')
        info=dict(connected_at=stamp(),engine=str(engine.__version__),python=platform.python_version(),
                  installation=str(PF),binding=str(engine.__file__),workspace=str(returned),
                  command=flags,elapsed_seconds=round(time.monotonic()-start,3),project_count=0,
                  binding_sha256=hashfile(BIND),pid=os.getpid())
        save(folder/'connection.json',info)
        stage('workspace_verified',seconds=info['elapsed_seconds'])
        require(info['engine']=='24.0.2','请先核对本次 PF 与归档版本',info['engine'])
        if mode!='probe':
            sys.path.insert(0,str(HERE))
            from shift_jobs import run_jobs
            if mode=='pilot': kw=dict(scenario='SHIFT',years=('Y0010',),kind='pilot',pilot_end=354)
            else:
                variant,year,kind=mode.split('-')
                kw=dict(scenario=variant,years=(year,),kind=kind)
            kw['buffer']=buffer
            stage('series',job=kw)
            report=run_jobs(app,engine,folder,**kw)
            require(report['status']=='completed','Results incomplete')
            if mode=='pilot': validate_pilot(folder,buffer)
        stage('finished')
def validate_pilot(folder,buffer=50):
    target=folder/'series/SHIFT_Y0010_NONE.csv'
    with target.open(encoding='utf-8-sig',newline='') as f:
        got=list(csv.DictReader(f))
    require(len(got)==355,'pilot row count',len(got))
    with (STEP5/'base_Y0010.csv').open(encoding='utf-8-sig',newline='') as f:
        rd=csv.DictReader(f)
        old=[next(rd) for _ in range(355)]
    require(all(int(x['hour'])==h and x['timestamp']==old[h]['timestamp'] for h,x in enumerate(got)),'pilot clock')
    compare={}
    for name in ['pcc_p_mw','pcc_q_mvar','min_main_pu','max_main_pu']:
        require(all(math.isfinite(float(row[name])) for row in got+old),'nonfinite',name)
        compare[name]=max(abs(float(r[name])-float(b[name])) for r,b in zip(got[:342],old[:342]))
    sys.path.insert(0,str(HERE))
    from shift_jobs import PILOTS
    changed=[]
    for h,(expected,expected_bess) in PILOTS[buffer].items():
        r=got[h]
        require(abs(float(r['source_pcc_mw'])-expected)<1.e-6,'changed schedule',h)
        require(abs(float(r['bess_total_p_mw'])-expected_bess)<.0005,'changed BESS',h)
        changed.append({k:r[k] for k in ('hour','timestamp','source_pcc_mw','pcc_p_mw','pcc_q_mvar','bess_total_p_mw','min_main_pu','max_main_pu')})
    result=dict(buffer_kw=buffer,count=355,first_unchanged=342,max_baseline_difference=compare,changed=changed,
                baseline_h354_mw=float(old[354]['pcc_p_mw']),h354_over_limit=float(got[354]['pcc_p_mw'])>22.500001)
    save(folder/'pilot_comparison.json',result)
    require(max(compare.values())<=1.e-4,'前342点回归偏差大于复核容差，保留结果待查',compare)
    print('H354 measured MW',got[354]['pcc_p_mw'],flush=True)
    return result
def run_one(root,mode,buffer=50):
    require(not occupied(),'已有 PowerFactory 会话，请保留该会话并在空闲时运行。')
    folder=root/mode
    folder.mkdir(exist_ok=False)
    env=os.environ.copy()
    env.update(PYTHONIOENCODING='utf-8',POWERSHELL_TELEMETRY_OPTOUT='1',DOTNET_CLI_TELEMETRY_OPTOUT='1')
    start=time.monotonic()
    print(stamp(),mode,folder,flush=True)
    limit=120
    log=folder/'run.log'
    problem=None
    with log.open('wb') as f:
        proc=subprocess.Popen([sys.executable,'-I','-B',str(Path(__file__).resolve()),'--worker',mode,str(folder),'--buffer',str(buffer)],
                              stdout=f,stderr=subprocess.STDOUT,cwd=folder,env=env)
        before=None
        try:
            while proc.poll() is None:
                time.sleep(1)
                if proc.poll() is not None:break
                elapsed=time.monotonic()-start
                if not (folder/'connection.json').exists() and elapsed>limit:
                    problem='启动阶段 120 秒未返回独立工作库'
                    break
                if (folder/'connection.json').is_file():
                    paths=[log,folder/'phase.json',*(folder/'series').glob('*.csv')]
                    last=max(p.stat().st_mtime for p in paths if p.exists())
                    if time.time()-last>1200:
                        problem='已连接，计算或退出阶段连续 1200 秒没有进度'
                        break
                    if int(elapsed)//30!=before:
                        before=int(elapsed)//30
                        print('progress',mode,int(elapsed),'s',log.read_bytes()[-220:].decode('utf-8','replace').splitlines()[-1:],flush=True)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=20)
    phase=json.loads(read(folder/'phase.json')) if (folder/'phase.json').is_file() else {}
    state=dict(exit_code=proc.returncode,elapsed_s=round(time.monotonic()-start,2),issue=problem,phase=phase,
               db_files=sum(p.is_file() for p in (folder/'db').rglob('*')),worker=proc.pid)
    save(folder/'exit.json',state)
    ok=not problem and proc.returncode==0 and phase.get('stage')=='finished'
    if not ok:
        print(log.read_bytes()[-1500:].decode('utf-8','replace'))
        raise RuntimeError(('已停止后续任务',mode,state))
    require(not occupied(),'PowerFactory 会话尚未释放，请核查。')
    if mode=='probe':return {'status':'connected','points':0}
    report=json.loads(read(folder/'series/report.json'))
    expected=355 if mode=='pilot' else (87600 if mode.endswith('n1') else 8760)
    require(report['buffer_kw']==buffer,'wrong report buffer')
    require(report['points']==expected,'结果数量错误',mode)
    items=report['outputs']
    require(len(items)==len({item['file'] for item in items})==(40 if mode.endswith('n1') else 1),'chunk count',mode)
    require(sum(item['points'] for item in items)==expected,'chunk points',mode)
    require(json.loads(read(folder/'series/inputs.json'))['source']==json.loads(read(root/'input_check.json'))['digests'],'digest changed',mode)
    for rec in items:
        require(hashfile(folder/'series'/rec['file'])==rec['sha256'],'结果摘要变化',rec['file'])
    return report
def run(mode,root,buffer=50):
    require(buffer in (50,52),'invalid buffer')
    rec=preflight(buffer=buffer)
    save(root/'preflight.json',rec)
    print('Output:',root,flush=True)
    if not rec['all_readable']:
        for item in rec['files']:
            if not item['readable']: print('Input unavailable:',item,flush=True)
    require(rec['python_ok'] and rec['all_readable'],'当前账号或运行环境无法读取全部配置或工程文件，尚未调用 PF。')
    if mode!='probe':
        sys.path.insert(0,str(HERE))
        from shift_jobs import dry_run
        digest=dry_run(buffer)
        save(root/'input_check.json',digest)
        require(digest['hours']==192720 and digest['series']==22,'输入队列有变')
    if mode=='check':
        print('Inputs OK. No PowerFactory session started.')
        return
    jobs=['probe'] if mode=='probe' else ['pilot']
    if mode=='all':
        jobs.extend(f'{v}-{y}-{kind}' for v in ('SHIFT',) for y in ('Y0010','Y0001') for kind in ('base','n1'))
    outcome=dict(buffer_kw=buffer,mode=mode,completed=[],production_points=0,planned=jobs,created=stamp())
    table=[]
    for job in jobs:
        report=run_one(root,job,buffer)
        outcome['completed'].append(job)
        if job not in ('probe','pilot'):
            outcome['production_points']+=report['points']
            for line in report['outputs']:
                table.append(dict(buffer_kw=buffer,job=job,**line))
            with (root/'native_summary.csv').open('w',encoding='utf-8-sig',newline='') as out:
                fields=list(dict.fromkeys(k for a in table for k in a))
                writer=csv.DictWriter(out,fieldnames=fields)
                writer.writeheader()
                writer.writerows(table)
        save(root/'progress.json',outcome)
    if mode=='all':require(outcome['production_points']==192720,'incomplete sequence count')
    outcome.update(finished=stamp(),status='execution_complete')
    save(root/'completed.json',outcome)
    print('Execution complete. Review limits and warnings separately.',flush=True)
def run_base(buffer):
    require(buffer in (50,52),'unsupported buffer')
    return HERE/'shift_runs' if buffer==50 else HERE/'shift_runs'/'B52'

def main():
    if hasattr(sys.stdout,'reconfigure') and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding='utf-8',errors='replace')
        sys.stderr.reconfigure(encoding='utf-8',errors='replace')
    if len(sys.argv)==6 and sys.argv[1]=='--worker' and sys.argv[4]=='--buffer':
        buffer=int(sys.argv[5])
        job=Path(sys.argv[3]).resolve()
        require(job.name==sys.argv[2] and job.parent.parent==run_base(buffer).resolve(),'worker folder mismatch')
        engine_child(job,sys.argv[2],buffer)
        return
    cli=argparse.ArgumentParser()
    cli.add_argument('mode',nargs='?',default='check',choices=['check','probe','pilot','all'])
    cli.add_argument('--buffer',type=int,choices=(50,52),default=50)
    args=cli.parse_args()
    base=run_base(args.buffer)
    base.mkdir(exist_ok=True,parents=True)
    target=Path(tempfile.mkdtemp(dir=base,prefix=datetime.datetime.now().strftime('%Y%m%d_%H%M%S_'))).resolve()
    try:
        import msvcrt
        with (HERE/'shift_runs'/'TR4.lock').open('a+b') as lock:
            lock.seek(0)
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
            run(args.mode,target,args.buffer)
    except Exception as exc:
        save(target/'failure.json',dict(time=stamp(),reason=str(exc),detail=traceback.format_exc()))
        print('FAILED',str(exc),'See',target,flush=True)
        return 1
    return 0
if __name__=='__main__':
    sys.exit(main())
