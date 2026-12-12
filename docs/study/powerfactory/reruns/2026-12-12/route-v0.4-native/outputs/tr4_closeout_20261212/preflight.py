import sys,os,tempfile,hashlib,subprocess,json,time,datetime
from pathlib import Path
dest=Path(__file__).resolve().parent
base=Path(os.getenv('PF_ROOT', os.path.join(os.environ.get('ProgramFiles', '.'), 'DIgSILENT', 'PowerFactory 2024')))
if len(sys.argv)>1:
 import faulthandler
 faulthandler.dump_traceback_later(40)
 wd=Path(sys.argv[1]);version=f'{sys.version_info.major}.{sys.version_info.minor}'
 sys.path.insert(0,str(base/'Python'/version));os.environ['PATH']=str(base)+os.pathsep+os.environ['PATH']
 handle=os.add_dll_directory(str(base))
 import powerfactory as pf
 print('module',pf.__file__,sys.version,flush=True)
 print('GetApplicationExt on',wd,flush=True)
 a=pf.GetApplicationExt(None,None,f'/general.workspacedirectory "{wd}"')
 assert a and Path(a.GetWorkspaceDirectory()).resolve()==wd
 print('confirmed isolated',a.GetWorkspaceDirectory(),pf.__version__,flush=True)
 faulthandler.cancel_dump_traceback_later()
else:
 status=[]
 for exe in [sys.executable,str(Path(sys.executable).parents[1]/'Python312/python.exe')]:
  if not Path(exe).is_file(): continue
  wd=Path(tempfile.mkdtemp(prefix='TR4_PF_test_',dir=Path.home()/'AppData/Local/Temp')).resolve()
  rec={'time':datetime.datetime.now().isoformat(),'python':exe,'directory':str(wd),'timeout_s':75,'module_sha256':hashlib.sha256((base/'Python'/('3.12' if '312' in exe else '3.10')/'powerfactory.pyd').read_bytes()).hexdigest()}
  try:
   proc=subprocess.run([exe,'-u','-B',str(Path(__file__).resolve()),str(wd)],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=75,cwd=dest)
   rec.update(code=proc.returncode,log=proc.stdout.decode('utf-8','replace')[:2700])
  except subprocess.TimeoutExpired as e:rec.update(code='timeout',log=(e.stdout or b'').decode('utf-8','replace')[:2700])
  status.append(rec);print(rec,flush=True)
  (dest/'pf_preflight.json').write_text(json.dumps(status,indent=2,ensure_ascii=False),encoding='utf8')
  if rec['code']==0:break
